"""Bound the anonymous experience on a single-instance, synthetic-data deployment."""

import re
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from time import monotonic

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select, text

from order_api.core.config import get_settings
from order_api.core.database import SessionLocal
from order_api.core.exceptions import AppError
from order_api.models import AuditLog, Order, Organization

_SLUG_PATTERN = r"^(demo|race)-[0-9a-f]{12}$"
_DEMO_WRITE = re.compile(
    r"/api/v1/(?:auth/(?:register|logout)|customers|products|orders"
    r"|orders/[0-9a-f-]{36}/(?:reserve|confirm)"
    r"|exceptions/[0-9a-f-]{36}/(?:claim|resolve|dismiss)"
    r"|deliveries/[0-9a-f-]{36}/replay)"
)
_LAST_MINUTE_CAP = 45
_LAST_DAY_CAP = 600
_BODY_LIMIT = 4096
_QUIET_AFTER_SECONDS = 90
_CLEANUP_INTERVAL_SECONDS = 600
_writes: deque[float] = deque()
_last_cleanup: float | None = None


def enforce_demo_identity(slug: str, email: str, name: str) -> None:
    if not get_settings().public_demo:
        return
    matched = re.fullmatch(_SLUG_PATTERN, slug)
    if matched:
        race = matched[1] == "race"
        expected_email = f"{'race' if race else 'owner'}+{slug[5:]}@demo.example.com"
        expected_name = "Race lab" if race else "Demo Operations"
        if email == expected_email and name == expected_name:
            return
    raise AppError("DEMO_ONLY", "Use the demo buttons to create a workspace.", status_code=403)


def _error(status: int, code: str, message: str, retry_after: str | None = None) -> JSONResponse:
    headers = {"Retry-After": retry_after} if retry_after is not None else None
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status_code=status, headers=headers
    )


async def limit_public_demo(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return await call_next(request)
    if request.method != "POST" or not _DEMO_WRITE.fullmatch(request.url.path):
        return _error(403, "DEMO_ONLY", "This action is not available in the hosted demo.")
    length = request.headers.get("content-length", "")
    if not re.fullmatch(r"[0-9]{1,5}", length) or int(length) > _BODY_LIMIT:
        return _error(413, "DEMO_REQUEST_TOO_LARGE", "This demo accepts small JSON requests only.")
    now = monotonic()
    while _writes and now - _writes[0] >= 86400:
        _writes.popleft()
    if len(_writes) >= _LAST_DAY_CAP:
        return _error(429, "DEMO_RATE_LIMIT", "Today's demo quota has been used.", "3600")
    if len(_writes) >= _LAST_MINUTE_CAP and now - _writes[-_LAST_MINUTE_CAP] < 60:
        return _error(429, "DEMO_RATE_LIMIT", "This demo is busy. Try again in a minute.", "60")
    _writes.append(now)
    return await call_next(request)


def public_demo_is_active() -> bool:
    return bool(_writes and monotonic() - _writes[-1] < _QUIET_AFTER_SECONDS)


def remove_old_demo_workspaces() -> None:
    """Delete only expired demo tenants, only on the separately named demo database."""
    global _last_cleanup
    cfg = get_settings()
    now = monotonic()
    if not cfg.public_demo or (
        _last_cleanup is not None and now - _last_cleanup < _CLEANUP_INTERVAL_SECONDS
    ):
        return
    with SessionLocal.begin() as db:
        if db.scalar(text("SELECT current_database()")) != cfg.public_demo_database:
            raise RuntimeError("Refusing demo cleanup on a different database")
        expired = db.scalars(
            select(Organization.id)
            .where(
                Organization.slug.op("~")(_SLUG_PATTERN),
                Organization.created_at < datetime.now(UTC) - timedelta(hours=24),
            )
            .limit(100)
        ).all()
        if expired:
            db.execute(delete(AuditLog).where(AuditLog.organization_id.in_(expired)))
            db.execute(delete(Order).where(Order.organization_id.in_(expired)))
            db.execute(delete(Organization).where(Organization.id.in_(expired)))
    _last_cleanup = now
