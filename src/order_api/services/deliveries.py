import uuid
from datetime import timedelta

import httpx
from sqlalchemy.orm import Session

from order_api.core.exceptions import conflict, not_found
from order_api.models import DeliveryAttempt, Order, OrderDelivery, User
from order_api.repositories.deliveries import claim_due, locked_delivery
from order_api.repositories.inventory import database_time
from order_api.services.audit import audit
from order_api.services.warehouse import notify

DELAYS = (2, 4, 8)
MAX_REPLAYS = 2


def enqueue_confirmation(db: Session, order: Order) -> None:
    """Called in the confirmation transaction, without any delivery work or commit."""
    event_id = uuid.uuid4()
    now = database_time(db)
    payload = {
        "event_id": str(event_id),
        "type": "order.confirmed",
        "occurred_at": now.isoformat(),
        "organization_id": str(order.organization_id),
        "order_id": str(order.id),
        "version": order.version,
        "currency": order.currency,
        "total_amount_cents": order.total_amount_cents,
        "items": [
            {"product_id": str(item.product_id), "quantity": item.quantity} for item in order.items
        ],
    }
    db.add(
        OrderDelivery(
            id=event_id,
            organization_id=order.organization_id,
            order_id=order.id,
            event_type=payload["type"],
            payload=payload,
            next_attempt_at=now,
        )
    )


def dispatch_due(db: Session, limit: int = 20) -> int:
    """One short transaction per local attempt. A crash rolls back both sides of the mock."""
    count = 0
    for _ in range(limit):
        event = claim_due(db)
        if event is None:
            break
        try:
            code = notify(db, event)
        except httpx.TransportError:
            code = None
        now = database_time(db)
        event.attempt_count += 1
        event.cycle_attempts += 1
        event.next_attempt_at = None
        if code is not None and 200 <= code < 300:
            event.delivered_at = now
            event.status = "delivered"
            event.last_error = None
        else:
            event.last_error = f"Warehouse HTTP {code}" if code is not None else "Transport failure"
            # Retry only transient failures. History is retained across manual replay cycles.
            index = event.cycle_attempts - 1
            retryable = code is None or code in (408, 429) or code >= 500
            if retryable and 0 <= index < len(DELAYS):
                event.next_attempt_at = now + timedelta(seconds=DELAYS[index])
            else:
                event.status = "failed"
        db.add(
            DeliveryAttempt(
                delivery_id=event.id,
                number=event.attempt_count,
                replay_count=event.replay_count,
                status_code=code,
                error=event.last_error,
            )
        )
        db.commit()
        count += 1
    return count


def replay(db: Session, event_id: uuid.UUID, actor: User, replay_count: int) -> OrderDelivery:
    event = locked_delivery(db, actor.organization_id, event_id)
    if event is None:
        raise not_found("Delivery")
    if event.status != "failed" or event.replay_count != replay_count:
        raise conflict("Only the current failed delivery can be replayed.")
    if event.replay_count >= MAX_REPLAYS:
        raise conflict("The replay limit was reached.")
    event.status = "pending"
    event.replay_count += 1
    event.cycle_attempts = 0
    event.next_attempt_at = database_time(db)
    audit(
        db,
        actor,
        "order",
        event.order_id,
        "delivery_replayed",
        {"event_id": str(event.id), "replay_count": event.replay_count},
    )
    db.commit()
    return event
