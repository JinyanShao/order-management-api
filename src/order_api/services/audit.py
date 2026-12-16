import uuid
from typing import Any

from sqlalchemy.orm import Session

from order_api.models import AuditLog, Order, User


def audit(
    db: Session,
    user: User,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    changes: dict[str, Any],
) -> None:
    db.add(
        AuditLog(
            organization_id=user.organization_id,
            actor_id=user.id,
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            changes=changes,
        )
    )


def system_event(db: Session, order: Order, action: str, changes: dict) -> None:
    db.add(
        AuditLog(
            organization_id=order.organization_id,
            actor_id=None,
            entity_type="order",
            entity_id=order.id,
            action=action,
            changes=changes,
        )
    )
