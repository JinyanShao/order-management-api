"""Stock on hand is unchanged until confirmation. Availability excludes live draft holds."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, raiseload

from order_api.models import Order, OrderItem, Product


def inventory(
    db: Session,
    org: uuid.UUID,
    product_ids: list[uuid.UUID],
    *,
    exclude_order: uuid.UUID | None = None,
):
    # One statement snapshot, with the same timestamp for every line. During a write,
    # call only AFTER locking all products, so a waiter sees the winner's new hold.
    at = func.statement_timestamp()
    reserved = (
        select(func.coalesce(func.sum(OrderItem.quantity), 0))
        .join(Order, Order.id == OrderItem.order_id)
        .where(
            OrderItem.product_id == Product.id,
            OrderItem.organization_id == org,
            Order.organization_id == org,
            Order.reservation_status == "held",
            Order.reservation_expires_at > at,
        )
    )
    if exclude_order is not None:
        reserved = reserved.where(Order.id != exclude_order)
    rows = db.execute(
        select(
            Product.id,
            Product.stock_quantity,
            reserved.scalar_subquery().label("reserved"),
            at.label("as_of"),
        ).where(Product.organization_id == org, Product.id.in_(product_ids))
    )
    return {row.id: row for row in rows}


def due_holds(db: Session, limit: int) -> list[Order]:
    return list(
        db.scalars(
            select(Order)
            .where(
                Order.reservation_status == "held",
                Order.reservation_expires_at <= func.statement_timestamp(),
            )
            .options(raiseload(Order.items))
            .order_by(Order.reservation_expires_at, Order.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )


def database_time(db: Session) -> datetime:
    return db.scalar(select(func.clock_timestamp()))
