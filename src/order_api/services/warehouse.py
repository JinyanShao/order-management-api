"""Signed local mock warehouse exchange. No sockets or external credentials."""

import hashlib
import hmac
import json
import secrets
import time
import uuid

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from order_api.core.config import get_settings
from order_api.models import MockReceipt, OrderDelivery

# Both mock endpoints run in this process. No key reuse with authentication.
_SIGNING_KEY = secrets.token_bytes(32)


def signature(timestamp: str, body: bytes) -> str:
    signed = timestamp.encode("ascii") + b"." + body
    return "sha256=" + hmac.new(_SIGNING_KEY, signed, hashlib.sha256).hexdigest()


def receive(db: Session, request: httpx.Request, *, offline: bool) -> httpx.Response:
    timestamp = request.headers.get("X-Event-Timestamp", "")
    provided = request.headers.get("X-Event-Signature", "")
    if (
        not timestamp.isascii()
        or not timestamp.isdecimal()
        or len(timestamp) > 12
        or abs(int(time.time()) - int(timestamp)) > 300
        or not hmac.compare_digest(signature(timestamp, request.content), provided)
    ):
        return httpx.Response(401)
    payload = json.loads(request.content)
    if request.headers.get("Idempotency-Key") != payload["event_id"]:
        return httpx.Response(400)
    if offline:
        return httpx.Response(503)
    db.execute(
        insert(MockReceipt).values(event_id=uuid.UUID(payload["event_id"])).on_conflict_do_nothing()
    )
    return httpx.Response(202)


def notify(db: Session, event: OrderDelivery) -> int:
    body = json.dumps(event.payload, sort_keys=True, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": str(event.id),
        "X-Event-Timestamp": timestamp,
        "X-Event-Signature": signature(timestamp, body),
    }
    offline = event.attempt_count < get_settings().warehouse_mock_failures
    transport = httpx.MockTransport(lambda request: receive(db, request, offline=offline))
    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
        response = client.post("https://warehouse.invalid/orders", headers=headers, content=body)
    return response.status_code
