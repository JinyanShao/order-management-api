import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from order_api.api.dependencies import require_roles
from order_api.api.responses import COMMON_ERROR_RESPONSES
from order_api.core.database import get_db
from order_api.models import User, UserRole
from order_api.repositories.exceptions import queue
from order_api.schemas import CloseException, ExceptionOut
from order_api.schemas.pagination import ListQuery, Page
from order_api.services.exceptions import transition
from order_api.services.resources import list_resources

router = APIRouter(prefix="/exceptions", tags=["exceptions"], responses=COMMON_ERROR_RESPONSES)
STAFF = require_roles(UserRole.owner, UserRole.manager, UserRole.staff)


@router.get("", response_model=Page[ExceptionOut])
def list_exceptions(
    query: ListQuery = Depends(), db: Session = Depends(get_db), actor: User = Depends(STAFF)
):
    return list_resources(db, queue, actor, query)


@router.post("/{task_id}/claim", response_model=ExceptionOut)
def claim(task_id: uuid.UUID, db: Session = Depends(get_db), actor: User = Depends(STAFF)):
    """Acknowledge and assign the task to the signed-in employee."""
    return transition(db, task_id, actor, "acknowledged")


@router.post("/{task_id}/resolve", response_model=ExceptionOut)
def resolve(
    task_id: uuid.UUID,
    payload: CloseException,
    db: Session = Depends(get_db),
    actor: User = Depends(STAFF),
):
    return transition(db, task_id, actor, "resolved", payload.reason)


@router.post("/{task_id}/dismiss", response_model=ExceptionOut)
def dismiss(
    task_id: uuid.UUID,
    payload: CloseException,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.owner, UserRole.manager)),
):
    return transition(db, task_id, actor, "dismissed", payload.reason)
