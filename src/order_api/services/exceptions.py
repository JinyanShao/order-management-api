import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from order_api.core.exceptions import conflict, not_found, permission_denied
from order_api.models import Order, OrderException, User, UserRole
from order_api.repositories.exceptions import ACTIVE, has_shortage, locked_task, stalled_orders
from order_api.services.audit import audit, system_event


def record_shortage(db: Session, order: Order, actor: User, details: dict) -> None:
    """Called under the draft lock, before ANY order or inventory mutation."""
    if has_shortage(db, order):
        return
    task = OrderException(
        id=uuid.uuid4(),
        organization_id=order.organization_id,
        order_id=order.id,
        order_version=order.version,
        kind="insufficient_stock",
        severity="high",
        details=details,
    )
    db.add(task)
    audit(
        db,
        actor,
        "order",
        order.id,
        "exception_opened",
        {"exception_id": str(task.id), "kind": task.kind, **details},
    )
    # Keep the operational signal even though the order operation returns 409.
    db.commit()


def detect_stalls(db: Session, limit: int = 100) -> int:
    orders = stalled_orders(db, limit)
    created = 0
    for order in orders:
        stmt = insert(OrderException).values(
            id=uuid.uuid4(),
            organization_id=order.organization_id,
            order_id=order.id,
            order_version=order.version,
            kind="stalled_order",
            severity="normal",
            details={"status": order.status.value, "since": order.updated_at.isoformat()},
        )
        # Even a concurrent winner committing between snapshot and lock acquisition
        # must not cause a duplicate audit or abort the rest of the batch.
        task = db.scalar(stmt.on_conflict_do_nothing().returning(OrderException))
        if task is None:
            continue
        created += 1
        system_event(
            db,
            order,
            "exception_opened",
            {"exception_id": str(task.id), "kind": task.kind, **task.details},
        )
    db.commit()
    return created


def transition(
    db: Session, task_id: uuid.UUID, actor: User, target: str, reason: str | None = None
) -> OrderException:
    task = locked_task(db, actor.organization_id, task_id)
    if task is None:
        raise not_found("Exception")
    if task.status not in ACTIVE:
        raise conflict("This exception is already closed.")
    previous = task.status
    if target == "acknowledged":
        if previous != "open":
            raise conflict("This exception has already been claimed.")
        task.assigned_to = actor.id
    elif target == "resolved":
        if previous != "acknowledged":
            raise conflict("Claim the exception before resolving it.")
        if task.assigned_to != actor.id:
            raise permission_denied("Only the assignee can resolve this exception.")
    elif target != "dismissed" or actor.role not in (UserRole.manager, UserRole.owner):
        raise permission_denied()
    task.status = target
    task.resolution = reason
    audit(
        db,
        actor,
        "order",
        task.order_id,
        "exception_" + target,
        {
            "exception_id": str(task.id),
            "from": previous,
            "to": target,
            "reason": reason,
            "assigned_to": str(task.assigned_to) if task.assigned_to else None,
        },
    )
    db.commit()
    db.refresh(task)
    return task
