import json
import time
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from order_api.core.config import get_settings
from order_api.core.database import SessionLocal
from order_api.models import MockReceipt, Order, OrderDelivery, OrderStatus, Product
from order_api.repositories.deliveries import claim_due
from order_api.repositories.inventory import database_time
from order_api.services import deliveries, orders, warehouse
from order_api.worker import run_cycle

from .operations_helpers import action, race, user_headers
from .test_api import seed_order
from .test_auth_and_crud import register

API = "/api/v1/deliveries"


def send():
    with SessionLocal() as db:
        return deliveries.dispatch_due(db)


def force_due():
    with SessionLocal() as db:
        event = db.scalar(select(OrderDelivery))
        assert event.status == "pending"
        event.next_attempt_at = database_time(db) - timedelta(seconds=1)
        db.commit()


def event_for(client, owner):
    data = client.get(API, headers=owner).json()
    assert data["total"] == 1
    return data["items"][0]


def confirm(client, owner):
    draft, _ = seed_order(client, owner)
    assert action(client, owner, draft, "confirm").status_code == 200
    return draft


@pytest.mark.alembic_schema
def test_atomic_order_event_and_concurrent_dispatch(client, owner):
    draft = confirm(client, owner)
    assert action(client, owner, draft, "confirm").status_code == 409
    event = event_for(client, owner)
    assert event["event_type"] == "order.confirmed"
    assert event["attempts"] == []
    assert event["order_id"] == draft["id"]
    with SessionLocal() as db:
        locked = claim_due(db)
        assert locked.payload["version"] == 2
        assert locked.payload["items"][0]["quantity"] == 3
        assert send() == 0
    assert sorted(race(send, send)) == [0, 1]
    done = event_for(client, owner)
    assert done["status"] == "delivered"
    assert done["attempts"][0]["status_code"] == 202
    assert done["delivered_at"]
    assert send() == 0
    with SessionLocal() as db:
        assert warehouse.notify(db, db.scalar(select(OrderDelivery))) == 202
        db.commit()
        assert db.scalar(select(func.count()).select_from(MockReceipt)) == 1


def test_enqueue_failure_rolls_back_order_inventory_audit_and_event(client, owner, monkeypatch):
    draft, product = seed_order(client, owner)

    def crash(db, order):
        deliveries.enqueue_confirmation(db, order)
        db.flush()
        raise RuntimeError("test outbox failure")

    monkeypatch.setattr(orders, "enqueue_confirmation", crash)
    with pytest.raises(RuntimeError, match="test outbox failure"):
        action(client, owner, draft, "confirm")
    assert client.get(API, headers=owner).json()["total"] == 0
    assert client.get(f"/api/v1/orders/{draft['id']}", headers=owner).json() == draft
    assert (
        client.get(f"/api/v1/products/{product['id']}", headers=owner).json()["stock_quantity"]
        == 10
    )
    assert client.get("/api/v1/audit-logs", headers=owner).json()["total"] == 1


def test_denied_order_never_enqueues(client, owner):
    draft, _ = seed_order(client, owner, stock=0)
    assert action(client, owner, draft, "confirm").status_code == 409
    assert client.get(API, headers=owner).json()["total"] == 0


def test_transient_outage_recovers_without_manual_replay(client, owner, monkeypatch):
    monkeypatch.setattr(get_settings(), "warehouse_mock_failures", 1)
    confirm(client, owner)
    run_cycle()
    retry = event_for(client, owner)
    assert retry["status"] == "pending"
    assert retry["last_error"] == "Warehouse HTTP 503"
    assert retry["next_attempt_at"] is not None
    assert send() == 0
    force_due()
    run_cycle()
    done = event_for(client, owner)
    assert done["last_error"] is None and done["next_attempt_at"] is None
    assert [a["status_code"] for a in done["attempts"]] == [503, 202]


def test_exhausted_deliveries_and_replay_are_tenant_scoped(client, owner, monkeypatch):
    monkeypatch.setattr(get_settings(), "warehouse_mock_failures", 4)
    confirm(client, owner)
    staff = user_headers(client, owner, "staff")
    manager = user_headers(client, owner, "manager")
    other = {"Authorization": "Bearer " + register(client)["access_token"]}
    for _ in range(4):
        force_due()
        assert send() == 1
    assert send() == 0
    event = event_for(client, manager)
    assert event["status"] == "failed" and event["next_attempt_at"] is None
    assert client.get(API + "?status=failed", headers=manager).json()["total"] == 1
    assert client.get(API, headers=staff).status_code == 403
    assert client.get(API, headers=other).json()["total"] == 0
    path = f"{API}/{event['id']}/replay"

    def replay(headers):
        return client.post(path, json={"replay_count": 0}, headers=headers)

    assert replay(other).status_code == 404
    assert replay(staff).status_code == 403
    assert (
        client.post(path, headers=owner, json={"replay_count": 0, "url": "not-allowed"}).status_code
        == 422
    )
    outcomes = race(lambda: replay(manager), lambda: replay(owner))
    assert sorted(r.status_code for r in outcomes) == [200, 409]
    assert send() == 1
    done = event_for(client, owner)
    assert done["id"] == event["id"] and done["status"] == "delivered"
    assert [a["status_code"] for a in done["attempts"]] == [503, 503, 503, 503, 202]
    assert done["attempts"][-1]["replay_count"] == 1
    assert (
        client.get("/api/v1/audit-logs?status=delivery_replayed", headers=owner).json()["total"]
        == 1
    )


def test_permanent_error_and_transport_failure_share_bounded_replay(client, owner, monkeypatch):
    confirm(client, owner)
    monkeypatch.setattr(deliveries, "notify", lambda *_: 401)
    assert send() == 1
    failed = event_for(client, owner)
    assert failed["status"] == "failed"
    path = f"{API}/{failed['id']}/replay"

    def timeout(*_):
        raise httpx.ReadTimeout("private diagnostic")

    monkeypatch.setattr(deliveries, "notify", timeout)
    for cycle in (0, 1):
        assert client.post(path, headers=owner, json={"replay_count": cycle}).status_code == 200
        for _ in range(4):
            force_due()
            assert send() == 1
    assert client.post(path, headers=owner, json={"replay_count": 2}).status_code == 409
    failed = event_for(client, owner)
    assert failed["attempt_count"] == 9
    assert failed["last_error"] == "Transport failure"
    assert "private diagnostic" not in json.dumps(failed)


def test_signature_covers_exact_payload_and_timestamp():
    raw = json.dumps({"event_id": str(uuid.uuid4())}).encode()
    current = str(int(time.time()))
    old = str(int(current) - 600)
    with SessionLocal() as db:

        def verify(timestamp, body):
            req = httpx.Request(
                "POST",
                "https://warehouse.invalid/orders",
                content=body,
                headers={
                    "X-Event-Timestamp": timestamp,
                    "X-Event-Signature": warehouse.signature(timestamp, raw),
                },
            )
            return warehouse.receive(db, req, offline=False).status_code

        assert verify(current, raw + b" ") == 401
        assert verify(old, raw) == 401
        assert verify(current, raw) == 400


def test_failed_maintenance_does_not_starve_delivery(client, owner, monkeypatch):
    from order_api import worker

    def broken_sweep(_db):
        raise RuntimeError("simulated maintenance failure")

    confirm(client, owner)
    monkeypatch.setattr(worker, "detect_stalls", broken_sweep)
    run_cycle()
    assert event_for(client, owner)["status"] == "delivered"


def test_cancelling_confirmed_order_preserves_and_delivers_historical_confirmation_event(
    client, owner
):
    draft, product = seed_order(client, owner, stock=10, quantity=3)
    confirmed = action(client, owner, draft, "confirm").json()
    assert confirmed["status"] == "confirmed"
    assert (
        client.get(f"/api/v1/products/{product['id']}", headers=owner).json()["stock_quantity"] == 7
    )

    # Cancel before worker dispatches the pending order.confirmed outbox event.
    cancelled = action(client, owner, confirmed, "cancel").json()
    assert cancelled["status"] == "cancelled"

    pending = event_for(client, owner)
    assert pending["status"] == "pending"
    assert pending["event_type"] == "order.confirmed"
    assert pending["attempts"] == []

    # Historical confirmation fact is still delivered without re-deducting restored stock.
    assert send() == 1
    delivered = event_for(client, owner)
    assert delivered["status"] == "delivered"
    assert [a["status_code"] for a in delivered["attempts"]] == [202]

    with SessionLocal() as db:
        db_order = db.get(Order, uuid.UUID(draft["id"]))
        db_product = db.get(Product, uuid.UUID(product["id"]))
        db_event = db.scalar(select(OrderDelivery).where(OrderDelivery.order_id == db_order.id))
        assert db_order.status == OrderStatus.cancelled
        assert db_order.version == 3
        assert db_product.stock_quantity == 10
        assert db_event.payload["version"] == 2
        assert db_event.payload["total_amount_cents"] == 3750
        assert db_event.payload["items"] == [{"product_id": product["id"], "quantity": 3}]
        assert db.scalar(select(func.count()).select_from(MockReceipt)) == 1


def test_cancelling_order_during_retries_and_replay_preserves_delivery_lifecycle(
    client, owner, monkeypatch
):
    # Case 1: Order cancelled while confirmation delivery is retrying after transient 503.
    monkeypatch.setattr(get_settings(), "warehouse_mock_failures", 1)
    first_draft, first_product = seed_order(client, owner, stock=5, quantity=2)
    first_confirmed = action(client, owner, first_draft, "confirm").json()
    assert send() == 1
    assert event_for(client, owner)["status"] == "pending"

    assert action(client, owner, first_confirmed, "cancel").status_code == 200
    assert (
        client.get(f"/api/v1/products/{first_product['id']}", headers=owner).json()[
            "stock_quantity"
        ]
        == 5
    )

    force_due()
    assert send() == 1
    first_done = event_for(client, owner)
    assert first_done["status"] == "delivered"
    assert [a["status_code"] for a in first_done["attempts"]] == [503, 202]

    # Case 2: Order cancelled after initial retry cycle fails; manual replay still delivers.
    monkeypatch.setattr(get_settings(), "warehouse_mock_failures", 4)
    second_draft, second_product = seed_order(client, owner, stock=6, quantity=1)
    second_confirmed = action(client, owner, second_draft, "confirm").json()
    for _ in range(4):
        with SessionLocal() as db:
            ev = db.scalar(
                select(OrderDelivery).where(OrderDelivery.order_id == uuid.UUID(second_draft["id"]))
            )
            ev.next_attempt_at = database_time(db) - timedelta(seconds=1)
            db.commit()
        assert send() == 1

    assert action(client, owner, second_confirmed, "cancel").status_code == 200
    assert (
        client.get(f"/api/v1/products/{second_product['id']}", headers=owner).json()[
            "stock_quantity"
        ]
        == 6
    )

    failed_items = client.get(API + "?status=failed", headers=owner).json()["items"]
    assert len(failed_items) == 1
    second_event = failed_items[0]
    assert second_event["order_id"] == second_draft["id"]

    replayed = client.post(
        f"{API}/{second_event['id']}/replay", json={"replay_count": 0}, headers=owner
    )
    assert replayed.status_code == 200, replayed.text
    assert send() == 1

    with SessionLocal() as db:
        stored = db.get(OrderDelivery, uuid.UUID(second_event["id"]))
        assert stored.status == "delivered"
        assert stored.attempt_count == 5
        assert stored.replay_count == 1
        assert db.scalar(select(func.count()).select_from(MockReceipt)) == 2


def test_due_deliveries_are_dispatched_in_next_attempt_order(client, owner):
    first = confirm(client, owner)
    second = confirm(client, owner)

    with SessionLocal() as db:
        now = database_time(db)
        ev_first = db.scalar(
            select(OrderDelivery).where(OrderDelivery.order_id == uuid.UUID(first["id"]))
        )
        ev_second = db.scalar(
            select(OrderDelivery).where(OrderDelivery.order_id == uuid.UUID(second["id"]))
        )
        ev_second.next_attempt_at = now - timedelta(seconds=10)
        ev_first.next_attempt_at = now - timedelta(seconds=5)
        db.commit()

    with SessionLocal() as db:
        assert deliveries.dispatch_due(db, limit=1) == 1

    with SessionLocal() as db:
        ev_first = db.scalar(
            select(OrderDelivery).where(OrderDelivery.order_id == uuid.UUID(first["id"]))
        )
        ev_second = db.scalar(
            select(OrderDelivery).where(OrderDelivery.order_id == uuid.UUID(second["id"]))
        )
        assert ev_second.status == "delivered"
        assert ev_first.status == "pending"

    with SessionLocal() as db:
        assert deliveries.dispatch_due(db, limit=1) == 1

    with SessionLocal() as db:
        ev_first = db.scalar(
            select(OrderDelivery).where(OrderDelivery.order_id == uuid.UUID(first["id"]))
        )
        assert ev_first.status == "delivered"
