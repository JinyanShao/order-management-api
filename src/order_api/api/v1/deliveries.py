import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from order_api.api.dependencies import require_roles
from order_api.api.responses import COMMON_ERROR_RESPONSES
from order_api.core.database import get_db
from order_api.models import User, UserRole
from order_api.repositories.deliveries import deliveries
from order_api.schemas import DeliveryOut, ReplayRequest
from order_api.schemas.pagination import ListQuery, Page
from order_api.services.deliveries import replay
from order_api.services.resources import list_resources

router = APIRouter(prefix="/deliveries", tags=["deliveries"], responses=COMMON_ERROR_RESPONSES)
MANAGERS = require_roles(UserRole.owner, UserRole.manager)


@router.get("", response_model=Page[DeliveryOut])
def list_deliveries(
    query: ListQuery = Depends(), db: Session = Depends(get_db), actor: User = Depends(MANAGERS)
):
    return list_resources(db, deliveries, actor, query)


@router.post("/{event_id}/replay", response_model=DeliveryOut)
def replay_delivery(
    event_id: uuid.UUID,
    payload: ReplayRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(MANAGERS),
):
    return replay(db, event_id, actor, payload.replay_count)
