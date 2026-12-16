import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from order_api.models import OrderDelivery
from order_api.repositories.base import TenantRepository

deliveries = TenantRepository(
    OrderDelivery,
    sortable={"created_at": OrderDelivery.created_at, "updated_at": OrderDelivery.updated_at},
    status_column=OrderDelivery.status,
    searchable=(OrderDelivery.event_type,),
    eager_options=(selectinload(OrderDelivery.attempts),),
)


def claim_due(db: Session) -> OrderDelivery | None:
    return db.scalar(
        select(OrderDelivery)
        .where(
            OrderDelivery.status == "pending",
            OrderDelivery.next_attempt_at <= func.statement_timestamp(),
        )
        .order_by(OrderDelivery.next_attempt_at, OrderDelivery.id)
        .limit(1)
        .execution_options(populate_existing=True)
        .with_for_update(skip_locked=True)
    )


def locked_delivery(db: Session, org: uuid.UUID, event_id: uuid.UUID) -> OrderDelivery | None:
    return db.scalar(deliveries.scoped(org).where(OrderDelivery.id == event_id).with_for_update())
