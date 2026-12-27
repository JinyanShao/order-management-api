import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from order_api.core.config import get_settings
from order_api.core.exceptions import AppError
from order_api.core.security import (
    create_access_token,
    create_refresh_token,
    decode_access_token,
    hash_password,
    hash_token,
    verify_password,
)
from order_api.models import OrderStatus
from order_api.schemas import OrderPatch
from order_api.services import orders
from order_api.services.orders import check_version, ensure_draft, recalculate


def test_password_hash_and_token_round_trip():
    password_hash = hash_password("correct-horse-battery-staple")
    assert password_hash != "correct-horse-battery-staple"
    assert verify_password("correct-horse-battery-staple", password_hash)
    assert not verify_password("wrong-password", password_hash)
    assert not verify_password("correct-horse-battery-staple", "damaged-hash")

    user_id = uuid.uuid4()
    access = create_access_token(user_id)
    assert decode_access_token(access) == user_id
    raw, digest, expires_at = create_refresh_token()
    assert digest == hash_token(raw)
    assert raw != digest
    assert expires_at > datetime.now(UTC)


def test_access_token_rejects_wrong_type_and_expiration():
    settings = get_settings()
    wrong_type = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "type": "refresh",
            "exp": datetime.now(UTC) + timedelta(minutes=1),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(wrong_type)
    expired = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "type": "access",
            "exp": datetime.now(UTC) - timedelta(seconds=1),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_access_token(expired)


def test_access_token_rejects_wrong_issuer_and_audience():
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(uuid.uuid4()),
        "type": "access",
        "exp": now + timedelta(minutes=1),
        "iat": now,
        "jti": str(uuid.uuid4()),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }

    wrong_issuer = jwt.encode(
        {**payload, "iss": "another-service"},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(jwt.InvalidIssuerError):
        decode_access_token(wrong_issuer)

    wrong_audience = jwt.encode(
        {**payload, "aud": "another-client"},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(jwt.InvalidAudienceError):
        decode_access_token(wrong_audience)


def test_order_amount_and_state_guards():
    order = SimpleNamespace(
        items=[SimpleNamespace(line_total_cents=250), SimpleNamespace(line_total_cents=750)],
        total_amount_cents=0,
        version=2,
        status=OrderStatus.draft,
    )
    recalculate(order)
    assert order.total_amount_cents == 1000
    assert order.version == 3
    check_version(order, 3)
    ensure_draft(order)

    with pytest.raises(AppError) as version_error:
        check_version(order, 2)
    assert version_error.value.code == "OPTIMISTIC_LOCK_CONFLICT"
    order.status = OrderStatus.shipped
    with pytest.raises(AppError) as state_error:
        ensure_draft(order)
    assert state_error.value.code == "INVALID_ORDER_TRANSITION"


def test_create_order_does_not_reclassify_unrelated_integrity_errors(monkeypatch):
    user = SimpleNamespace(id=uuid.uuid4(), organization_id=uuid.uuid4())
    customer_id = uuid.uuid4()
    product_id = uuid.uuid4()
    payload = SimpleNamespace(
        customer_id=customer_id,
        currency="CHF",
        items=[SimpleNamespace(product_id=product_id, quantity=1)],
        model_dump=lambda **_: {
            "customer_id": str(customer_id),
            "currency": "CHF",
            "items": [{"product_id": str(product_id), "quantity": 1}],
        },
    )

    class FailingSession:
        def __init__(self):
            self.rolled_back = False

        def add(self, _obj):
            pass

        def flush(self):
            pass

        def commit(self):
            raise IntegrityError("INSERT", {}, Exception("unrelated constraint"))

        def rollback(self):
            self.rolled_back = True

    session = FailingSession()
    monkeypatch.setattr(orders, "find_idempotency_record", lambda *_: None)
    monkeypatch.setattr(orders, "find_customer", lambda *_: SimpleNamespace(id=customer_id))
    monkeypatch.setattr(
        orders,
        "product_for_item",
        lambda *_: SimpleNamespace(id=product_id, unit_price_cents=500),
    )

    with pytest.raises(IntegrityError):
        orders.create_order(session, payload, user, "same-key")
    assert session.rolled_back


def test_order_patch_schema_rejects_explicit_null_and_normalizes_currency():
    omitted = OrderPatch(version=1)
    assert omitted.model_dump(exclude_unset=True, exclude={"version"}) == {}

    normalized = OrderPatch(version=1, currency="chf")
    assert normalized.currency == "CHF"
    assert normalized.model_dump(exclude_unset=True, exclude={"version"}) == {"currency": "CHF"}

    with pytest.raises(ValidationError):
        OrderPatch(version=1, currency=None)
    with pytest.raises(ValidationError):
        OrderPatch(version=1, customer_id=None)
