import hashlib
import json
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from order_api.core.exceptions import AppError, conflict, not_found
from order_api.core.limits import PG_INT_MAX
from order_api.models import (
    IdempotencyRecord,
    Order,
    OrderItem,
    OrderStatus,
    Product,
    User,
)
from order_api.repositories.inventory import database_time, due_holds, inventory
from order_api.repositories.order_repository import (
    find_active_product,
    find_customer,
    find_idempotency_record,
    find_order,
    lock_products,
)
from order_api.schemas import (
    OrderCreate,
    OrderItemCreate,
    OrderItemPatch,
    OrderPatch,
    ReservationRequest,
)
from order_api.services.audit import audit, system_event
from order_api.services.deliveries import enqueue_confirmation
from order_api.services.exceptions import record_shortage


def get_order(db: Session, order_id: uuid.UUID, user: User, *, lock: bool = False) -> Order:
    order = find_order(db, order_id, user.organization_id, lock=lock)
    if order is None:
        raise not_found("Order")
    return order


def check_version(order: Order, version: int) -> None:
    if order.version != version:
        raise AppError(
            "OPTIMISTIC_LOCK_CONFLICT",
            "The order was modified; reload it and retry.",
            status_code=409,
            details={"current_version": order.version, "provided_version": version},
        )


def ensure_draft(order: Order) -> None:
    if order.status != OrderStatus.draft:
        raise AppError(
            "INVALID_ORDER_TRANSITION",
            "Only draft orders can be modified.",
            status_code=409,
        )


def cap_order_int32(value: int, *, field: str) -> int:
    if value > PG_INT_MAX:
        raise AppError(
            "VALIDATION_ERROR",
            f"{field} exceeds the supported maximum.",
            status_code=422,
            details={"value": value, "max": PG_INT_MAX},
        )
    return value


def checked_line_total(unit_price_cents: int, quantity: int) -> int:
    return cap_order_int32(
        unit_price_cents * quantity,
        field="Order line total",
    )


def checked_order_total(items: Iterable[OrderItem]) -> int:
    return cap_order_int32(
        sum(item.line_total_cents for item in items),
        field="Order total",
    )


def increment_version(order: Order) -> None:
    if order.version >= PG_INT_MAX:
        raise AppError(
            "RESOURCE_CONFLICT",
            "Order version limit reached.",
            status_code=409,
            details={"version": order.version, "max": PG_INT_MAX},
        )
    order.version += 1


def recalculate(order: Order) -> None:
    order.total_amount_cents = checked_order_total(order.items)
    increment_version(order)


def product_for_item(db: Session, item: OrderItemCreate, user: User) -> Product:
    product = find_active_product(db, item.product_id, user.organization_id)
    if product is None:
        raise not_found("Active product")
    return product


def resolve_idempotency(
    db: Session, record: IdempotencyRecord, request_hash: str, user: User
) -> Order:
    if record.request_hash != request_hash:
        raise AppError(
            "IDEMPOTENCY_CONFLICT",
            "Idempotency-Key was already used with another request.",
            status_code=409,
        )
    return get_order(db, record.order_id, user)


def create_order(db: Session, payload: OrderCreate, user: User, key: str) -> Order:
    request_hash = hashlib.sha256(
        json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    existing = find_idempotency_record(db, user.organization_id, user.id, key)
    if existing is not None:
        return resolve_idempotency(db, existing, request_hash, user)

    customer = find_customer(db, payload.customer_id, user.organization_id)
    if customer is None:
        raise not_found("Customer")
    if len({item.product_id for item in payload.items}) != len(payload.items):
        raise AppError("VALIDATION_ERROR", "Duplicate products are not allowed.", status_code=422)
    try:
        prepared: list[tuple[Product, int, int]] = []
        total_amount_cents = 0
        for requested in payload.items:
            product = product_for_item(db, requested, user)
            line_total_cents = checked_line_total(product.unit_price_cents, requested.quantity)
            total_amount_cents = cap_order_int32(
                total_amount_cents + line_total_cents,
                field="Order total",
            )
            prepared.append((product, requested.quantity, line_total_cents))
        order = Order(
            organization_id=user.organization_id,
            customer_id=payload.customer_id,
            currency=payload.currency,
            total_amount_cents=total_amount_cents,
            created_by=user.id,
        )
        db.add(order)
        for product, quantity, line_total_cents in prepared:
            order.items.append(
                OrderItem(
                    organization_id=user.organization_id,
                    product_id=product.id,
                    quantity=quantity,
                    unit_price_cents=product.unit_price_cents,
                    line_total_cents=line_total_cents,
                )
            )
        db.flush()
        audit(db, user, "order", order.id, "created", {"status": "draft"})
        db.add(
            IdempotencyRecord(
                organization_id=user.organization_id,
                user_id=user.id,
                key=key,
                request_hash=request_hash,
                order_id=order.id,
            )
        )
        db.commit()
        db.refresh(order)
        return order
    except IntegrityError:
        db.rollback()
        record = find_idempotency_record(db, user.organization_id, user.id, key)
        if record is not None:
            return resolve_idempotency(db, record, request_hash, user)
        raise


def is_live(order: Order, at: datetime) -> bool:
    return (
        order.reservation_status == "held"
        and order.reservation_expires_at is not None
        and order.reservation_expires_at > at
    )


def ensure_editable(db: Session, order: Order) -> None:
    ensure_draft(order)
    if order.reservation_status == "held":
        if is_live(order, database_time(db)):
            raise conflict("Release the inventory hold before editing this draft.")
        expire(db, order)


def expire(db: Session, order: Order) -> None:
    order.reservation_status = "expired"
    system_event(
        db, order, "reservation_expired", {"expires_at": order.reservation_expires_at.isoformat()}
    )


def expire_holds(db: Session, limit: int = 100) -> int:
    orders = due_holds(db, limit)
    for order in orders:
        expire(db, order)
        increment_version(order)
    db.commit()
    return len(orders)


def checked_inventory(
    db: Session, order: Order, user: User, *, confirming: bool
) -> tuple[dict[uuid.UUID, Product], datetime]:
    if not order.items:
        raise AppError(
            "INVALID_ORDER_TRANSITION", "An empty order has no inventory.", status_code=409
        )
    ids = [line.product_id for line in order.items]
    products = lock_products(db, ids, user.organization_id)
    stock = inventory(db, user.organization_id, ids, exclude_order=order.id)
    at = next(iter(stock.values())).as_of if stock else database_time(db)
    if confirming and order.reservation_status in ("held", "expired") and not is_live(order, at):
        raise AppError("RESERVATION_EXPIRED", "Reserve again before confirming.", status_code=409)
    if not confirming and is_live(order, at):
        raise conflict("This order already has a live reservation.")
    for item in order.items:
        product = products.get(item.product_id)
        row = stock.get(item.product_id)
        available = row.stock_quantity - row.reserved if row else 0
        if not product or available < item.quantity:
            sku = product.sku if product else str(item.product_id)
            record_shortage(
                db,
                order,
                user,
                {
                    "sku": sku,
                    "product_id": str(item.product_id),
                    "available": available,
                    "requested": item.quantity,
                },
            )
            raise AppError(
                "INSUFFICIENT_STOCK",
                f"Insufficient stock for product {sku}.",
                status_code=409,
                details={"available": available, "requested": item.quantity},
            )
    return products, at


def reserve(db: Session, order_id: uuid.UUID, user: User, payload: ReservationRequest) -> Order:
    order = get_order(db, order_id, user, lock=True)
    ensure_draft(order)
    check_version(order, payload.version)
    if order.version >= PG_INT_MAX - 1:
        raise conflict("No version remaining for release or conversion.")
    _, at = checked_inventory(db, order, user, confirming=False)
    if order.reservation_status == "held":
        expire(db, order)
    order.reservation_status = "held"
    order.reservation_expires_at = at + timedelta(seconds=payload.ttl_seconds)
    increment_version(order)
    audit(
        db,
        user,
        "order",
        order.id,
        "reservation_created",
        {"expires_at": order.reservation_expires_at.isoformat()},
    )
    db.commit()
    db.refresh(order)
    return order


def end_hold(db: Session, order: Order, user: User, status: str) -> None:
    order.reservation_status = status
    order.reservation_expires_at = None
    audit(db, user, "order", order.id, "reservation_" + status, {})


def release(db: Session, order_id: uuid.UUID, user: User, version: int) -> Order:
    order = get_order(db, order_id, user, lock=True)
    ensure_draft(order)
    check_version(order, version)
    if order.reservation_status != "held":
        raise conflict("There is no hold to release.")
    if is_live(order, database_time(db)):
        end_hold(db, order, user, "released")
    else:
        expire(db, order)
    increment_version(order)
    db.commit()
    db.refresh(order)
    return order


def transition_order(
    db: Session, order_id: uuid.UUID, user: User, version: int, target: OrderStatus
) -> Order:
    order = get_order(db, order_id, user, lock=True)
    check_version(order, version)
    allowed = {
        OrderStatus.confirmed: {OrderStatus.draft},
        OrderStatus.processing: {OrderStatus.confirmed},
        OrderStatus.shipped: {OrderStatus.processing},
        OrderStatus.cancelled: {
            OrderStatus.draft,
            OrderStatus.confirmed,
            OrderStatus.processing,
        },
    }
    if order.status not in allowed[target]:
        raise AppError(
            "INVALID_ORDER_TRANSITION",
            f"Cannot transition from {order.status.value} to {target.value}.",
            status_code=409,
            details={"from": order.status.value, "to": target.value},
        )
    previous = order.status
    if target == OrderStatus.confirmed:
        products, _ = checked_inventory(db, order, user, confirming=True)
        for item in order.items:
            products[item.product_id].stock_quantity -= item.quantity
        if order.reservation_status == "held":
            end_hold(db, order, user, "converted")
    elif target == OrderStatus.cancelled and order.reservation_status == "held":
        if is_live(order, database_time(db)):
            end_hold(db, order, user, "released")
        else:
            expire(db, order)
    elif target == OrderStatus.cancelled and previous in {
        OrderStatus.confirmed,
        OrderStatus.processing,
    }:
        products = lock_products(
            db, [item.product_id for item in order.items], user.organization_id
        )
        restorations: list[tuple[Product, int]] = []
        for item in order.items:
            product = products.get(item.product_id)
            if product is None:
                raise not_found("Product")
            restored_stock = product.stock_quantity + item.quantity
            if restored_stock > PG_INT_MAX:
                raise conflict(
                    "Restoring stock would exceed the supported maximum.",
                    {
                        "product_id": str(product.id),
                        "stock_quantity": product.stock_quantity,
                        "restore_quantity": item.quantity,
                        "max": PG_INT_MAX,
                    },
                )
            restorations.append((product, restored_stock))
        for product, restored_stock in restorations:
            product.stock_quantity = restored_stock
    order.status = target
    increment_version(order)
    if target == OrderStatus.confirmed:
        enqueue_confirmation(db, order)
    audit(
        db,
        user,
        "order",
        order.id,
        "status_changed",
        {"from": previous.value, "to": target.value},
    )
    db.commit()
    db.refresh(order)
    return order


def update_order(db: Session, order_id: uuid.UUID, payload: OrderPatch, user: User) -> Order:
    order = get_order(db, order_id, user, lock=True)
    ensure_editable(db, order)
    check_version(order, payload.version)
    values = payload.model_dump(exclude_unset=True, exclude={"version"})
    if (
        "customer_id" in values
        and find_customer(db, values["customer_id"], user.organization_id) is None
    ):
        raise not_found("Customer")
    for field, value in values.items():
        setattr(order, field, value)
    increment_version(order)
    audit_changes = payload.model_dump(mode="json", exclude_unset=True, exclude={"version"})
    audit(db, user, "order", order.id, "updated", audit_changes)
    db.commit()
    db.refresh(order)
    return order


def delete_draft(db: Session, order_id: uuid.UUID, version: int, user: User) -> None:
    order = get_order(db, order_id, user, lock=True)
    ensure_editable(db, order)
    check_version(order, version)
    audit(db, user, "order", order.id, "deleted", {})
    db.delete(order)
    db.commit()


def add_item(
    db: Session, order_id: uuid.UUID, payload: OrderItemCreate, version: int, user: User
) -> Order:
    order = get_order(db, order_id, user, lock=True)
    ensure_editable(db, order)
    check_version(order, version)
    product = product_for_item(db, payload, user)
    if any(item.product_id == product.id for item in order.items):
        raise AppError("RESOURCE_CONFLICT", "Product already exists in order.", status_code=409)
    line_total_cents = checked_line_total(product.unit_price_cents, payload.quantity)
    cap_order_int32(
        order.total_amount_cents + line_total_cents,
        field="Order total",
    )
    order.items.append(
        OrderItem(
            organization_id=user.organization_id,
            product_id=product.id,
            quantity=payload.quantity,
            unit_price_cents=product.unit_price_cents,
            line_total_cents=line_total_cents,
        )
    )
    recalculate(order)
    audit(db, user, "order", order.id, "item_added", {"product_id": str(product.id)})
    db.commit()
    db.refresh(order)
    return order


def update_item(
    db: Session,
    order_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: OrderItemPatch,
    user: User,
) -> Order:
    order = get_order(db, order_id, user, lock=True)
    ensure_editable(db, order)
    check_version(order, payload.version)
    item = next((item for item in order.items if item.id == item_id), None)
    if item is None:
        raise not_found("Order item")
    line_total_cents = checked_line_total(item.unit_price_cents, payload.quantity)
    cap_order_int32(
        order.total_amount_cents - item.line_total_cents + line_total_cents,
        field="Order total",
    )
    item.quantity = payload.quantity
    item.line_total_cents = line_total_cents
    recalculate(order)
    audit(db, user, "order", order.id, "item_updated", {"item_id": str(item.id)})
    db.commit()
    db.refresh(order)
    return order


def delete_item(
    db: Session, order_id: uuid.UUID, item_id: uuid.UUID, version: int, user: User
) -> Order:
    order = get_order(db, order_id, user, lock=True)
    ensure_editable(db, order)
    check_version(order, version)
    item = next((item for item in order.items if item.id == item_id), None)
    if item is None:
        raise not_found("Order item")
    order.items.remove(item)
    recalculate(order)
    audit(db, user, "order", order.id, "item_deleted", {"item_id": str(item_id)})
    db.commit()
    db.refresh(order)
    return order
