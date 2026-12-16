import uuid
from datetime import timedelta

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, raiseload

from order_api.models import Order, OrderException, OrderStatus
from order_api.repositories.base import TenantRepository

ACTIVE = ("open", "acknowledged")
queue = TenantRepository(
    OrderException,
    sortable={"created_at": OrderException.created_at, "updated_at": OrderException.updated_at},
    status_column=OrderException.status,
    searchable=(OrderException.kind, OrderException.severity),
)


def has_shortage(db: Session, order: Order) -> bool:
    return db.scalar(
        select(
            exists().where(
                OrderException.organization_id == order.organization_id,
                OrderException.order_id == order.id,
                OrderException.kind == "insufficient_stock",
                OrderException.status.in_(ACTIVE),
            )
        )
    )


def locked_task(db: Session, org: uuid.UUID, task_id: uuid.UUID) -> OrderException | None:
    return db.scalar(queue.scoped(org).where(OrderException.id == task_id).with_for_update())


def stalled_orders(db: Session, limit: int) -> list[Order]:
    # A closed task suppresses a repeat alert for the same order version.
    seen = exists().where(
        OrderException.organization_id == Order.organization_id,
        OrderException.order_id == Order.id,
        OrderException.kind == "stalled_order",
        or_(OrderException.status.in_(ACTIVE), OrderException.order_version == Order.version),
    )
    return list(
        db.scalars(
            select(Order)
            .where(
                Order.status.in_((OrderStatus.confirmed, OrderStatus.processing)),
                Order.updated_at <= func.statement_timestamp() - timedelta(hours=24),
                ~seen,
            )
            .options(raiseload(Order.items))
            .order_by(Order.updated_at, Order.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
