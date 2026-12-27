import concurrent.futures
import threading
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from order_api.core.database import SessionLocal
from order_api.main import app
from order_api.models import (
    AuditLog,
    IdempotencyRecord,
    Order,
    OrderDelivery,
    OrderException,
    OrderItem,
    OrderStatus,
    Product,
)
from order_api.services import orders as order_service


def create_customer_product(client, headers, *, sku, stock=10):
    customer = client.post(
        "/api/v1/customers", json={"name": f"Buyer {sku}"}, headers=headers
    ).json()
    product = client.post(
        "/api/v1/products",
        json={
            "sku": sku,
            "name": f"Product {sku}",
            "unit_price_cents": 500,
            "stock_quantity": stock,
        },
        headers=headers,
    ).json()
    return customer, product


def create_order(client, headers, customer_id, product_id, *, quantity=1, key=None):
    response = client.post(
        "/api/v1/orders",
        json={
            "customer_id": customer_id,
            "currency": "USD",
            "items": [{"product_id": product_id, "quantity": quantity}],
        },
        headers={**headers, "Idempotency-Key": key or str(uuid.uuid4())},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_order_items_full_lifecycle_audit_and_delete(client, owner):
    customer, first_product = create_customer_product(client, owner, sku="LIFE-1")
    second_product = client.post(
        "/api/v1/products",
        json={
            "sku": "LIFE-2",
            "name": "Second",
            "unit_price_cents": 250,
            "stock_quantity": 10,
        },
        headers=owner,
    ).json()
    order = create_order(client, owner, customer["id"], first_product["id"], key="lifecycle")
    added = client.post(
        f"/api/v1/orders/{order['id']}/items?version={order['version']}",
        json={"product_id": second_product["id"], "quantity": 2},
        headers=owner,
    )
    assert added.status_code == 200, added.text
    order = added.json()
    second_item = next(
        item for item in order["items"] if item["product_id"] == second_product["id"]
    )
    patched = client.patch(
        f"/api/v1/orders/{order['id']}/items/{second_item['id']}",
        json={"quantity": 3, "version": order["version"]},
        headers=owner,
    )
    assert patched.status_code == 200
    order = patched.json()
    assert order["total_amount_cents"] == 1250
    first_item = next(item for item in order["items"] if item["product_id"] == first_product["id"])
    deleted = client.delete(
        f"/api/v1/orders/{order['id']}/items/{first_item['id']}?version={order['version']}",
        headers=owner,
    )
    order = deleted.json()
    assert order["total_amount_cents"] == 750

    confirmed = client.post(
        f"/api/v1/orders/{order['id']}/confirm",
        json={"version": order["version"]},
        headers=owner,
    ).json()
    processing = client.post(
        f"/api/v1/orders/{order['id']}/start-processing",
        json={"version": confirmed["version"]},
        headers=owner,
    ).json()
    shipped = client.post(
        f"/api/v1/orders/{order['id']}/ship",
        json={"version": processing["version"]},
        headers=owner,
    ).json()
    invalid_cancel = client.post(
        f"/api/v1/orders/{order['id']}/cancel",
        json={"version": shipped["version"]},
        headers=owner,
    )
    assert invalid_cancel.status_code == 409
    assert invalid_cancel.json()["error"]["code"] == "INVALID_ORDER_TRANSITION"

    audits = client.get(f"/api/v1/orders/{order['id']}/audit-logs?sort=created_at", headers=owner)
    assert audits.status_code == 200
    assert audits.json()["total"] >= 7
    assert client.get("/api/v1/audit-logs?search=status", headers=owner).json()["total"] >= 3

    draft = create_order(
        client, owner, customer["id"], first_product["id"], key="delete-idempotent-draft"
    )
    assert (
        client.delete(
            f"/api/v1/orders/{draft['id']}?version={draft['version']}", headers=owner
        ).status_code
        == 204
    )


def test_customer_delete_rollback_when_referenced(client, owner):
    customer, product = create_customer_product(client, owner, sku="ROLLBACK")
    create_order(client, owner, customer["id"], product["id"])
    response = client.delete(f"/api/v1/customers/{customer['id']}", headers=owner)
    assert response.status_code == 409
    assert client.get(f"/api/v1/customers/{customer['id']}", headers=owner).status_code == 200


def test_concurrent_confirmation_never_oversells(client, owner):
    customer, product = create_customer_product(client, owner, sku="CONCURRENT", stock=1)
    first = create_order(client, owner, customer["id"], product["id"], key="concurrent-1")
    second = create_order(client, owner, customer["id"], product["id"], key="concurrent-2")
    barrier = threading.Barrier(2)

    def confirm(order):
        barrier.wait()
        return client.post(
            f"/api/v1/orders/{order['id']}/confirm",
            json={"version": order["version"]},
            headers=owner,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(confirm, (first, second)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    failed = next(response for response in responses if response.status_code == 409)
    assert failed.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    remaining = client.get(f"/api/v1/products/{product['id']}", headers=owner).json()
    assert remaining["stock_quantity"] == 0


def test_concurrent_order_creation_with_same_idempotency_key_returns_one_order(client, owner):
    customer, product = create_customer_product(client, owner, sku="IDEMPOTENCY-CONCURRENT")
    body = {
        "customer_id": customer["id"],
        "currency": "USD",
        "items": [{"product_id": product["id"], "quantity": 1}],
    }
    headers = {**owner, "Idempotency-Key": "concurrent-same-key"}
    barrier = threading.Barrier(2)

    def create_with_independent_client():
        with TestClient(app) as independent_client:
            barrier.wait(timeout=5)
            return independent_client.post("/api/v1/orders", json=body, headers=headers)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: create_with_independent_client(), range(2)))

    assert [response.status_code for response in responses] == [201, 201]
    order_ids = {response.json()["id"] for response in responses}
    assert len(order_ids) == 1

    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 1
        records = db.scalars(
            select(IdempotencyRecord).where(IdempotencyRecord.key == "concurrent-same-key")
        ).all()
    assert len(records) == 1
    assert str(records[0].order_id) == order_ids.pop()


def test_order_patch_validation_normalization_and_state_preservation(client, owner):
    first_customer, product = create_customer_product(client, owner, sku="PATCH-SEMANTICS", stock=8)
    second_customer = client.post(
        "/api/v1/customers", json={"name": "Second Buyer"}, headers=owner
    ).json()
    other_org = client.post(
        "/api/v1/auth/register",
        json={
            "organization_name": "Patch Other Org",
            "organization_slug": "patch-other-org",
            "email": "owner@patch-other.example.com",
            "password": "correct-horse-battery-staple",
        },
    ).json()
    other_headers = {"Authorization": f"Bearer {other_org['access_token']}"}
    other_customer = client.post(
        "/api/v1/customers", json={"name": "Foreign Buyer"}, headers=other_headers
    ).json()

    order = create_order(client, owner, first_customer["id"], product["id"], key="patch-base")
    url = f"/api/v1/orders/{order['id']}"
    initial_audits = client.get(f"{url}/audit-logs", headers=owner).json()["total"]

    # Explicit null for non-nullable fields is rejected with 422 and leaves state untouched.
    for payload, expected_locations in (
        ({"version": order["version"], "currency": None}, {"body.currency"}),
        ({"version": order["version"], "customer_id": None}, {"body.customer_id"}),
        (
            {"version": order["version"], "currency": None, "customer_id": None},
            {"body.currency", "body.customer_id"},
        ),
        ({"version": order["version"], "currency": "invalid"}, {"body.currency"}),
    ):
        response = client.patch(url, json=payload, headers=owner)
        assert response.status_code == 422, response.text
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        locations = {item["location"] for item in error["details"]}
        assert expected_locations.issubset(locations)
        current = client.get(url, headers=owner).json()
        assert current == order
        assert (
            client.get(f"/api/v1/products/{product['id']}", headers=owner).json()["stock_quantity"]
            == 8
        )
        assert client.get(f"{url}/audit-logs", headers=owner).json()["total"] == initial_audits

    # Cross-tenant customer_id returns 404 and leaves order and audits unchanged.
    foreign = client.patch(
        url,
        json={"version": order["version"], "customer_id": other_customer["id"]},
        headers=owner,
    )
    assert foreign.status_code == 404, foreign.text
    assert foreign.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
    assert client.get(url, headers=owner).json() == order
    assert client.get(f"{url}/audit-logs", headers=owner).json()["total"] == initial_audits

    # Valid lowercase currency normalizes to uppercase and preserves omitted customer_id.
    patched_currency = client.patch(
        url, json={"version": order["version"], "currency": "chf"}, headers=owner
    )
    assert patched_currency.status_code == 200, patched_currency.text
    order = patched_currency.json()
    assert order["currency"] == "CHF"
    assert order["customer_id"] == first_customer["id"]
    assert order["version"] == 2

    # Valid customer_id updates customer, preserves omitted currency, and writes JSON audit.
    patched_customer = client.patch(
        url, json={"version": order["version"], "customer_id": second_customer["id"]}, headers=owner
    )
    assert patched_customer.status_code == 200, patched_customer.text
    order = patched_customer.json()
    assert order["customer_id"] == second_customer["id"]
    assert order["currency"] == "CHF"
    assert order["version"] == 3

    # Omitting both mutable fields preserves both values.
    omitted_both = client.patch(url, json={"version": order["version"]}, headers=owner)
    assert omitted_both.status_code == 200, omitted_both.text
    order = omitted_both.json()
    assert order["customer_id"] == second_customer["id"]
    assert order["currency"] == "CHF"
    assert order["version"] == 4

    audits = client.get(f"{url}/audit-logs?sort=created_at", headers=owner).json()["items"]
    update_changes = [entry["changes"] for entry in audits if entry["action"] == "updated"]
    assert update_changes == [
        {"currency": "CHF"},
        {"customer_id": second_customer["id"]},
        {},
    ]

    # OpenAPI reflects optional, non-nullable OrderPatch fields.
    schema = client.get("/openapi.json").json()["components"]["schemas"]["OrderPatch"]
    assert schema["required"] == ["version"]
    assert schema["properties"]["currency"]["type"] == "string"
    assert schema["properties"]["customer_id"]["type"] == "string"
    assert "anyOf" not in schema["properties"]["currency"]
    assert "anyOf" not in schema["properties"]["customer_id"]


def test_concurrent_order_creation_same_key_different_payload_returns_idempotency_conflict(
    client, owner, monkeypatch
):
    customer, product = create_customer_product(client, owner, sku="IDEMPOTENCY-MISMATCH")
    headers = {**owner, "Idempotency-Key": "concurrent-mismatch-key"}
    payloads = (
        {
            "customer_id": customer["id"],
            "currency": "CHF",
            "items": [{"product_id": product["id"], "quantity": 1}],
        },
        {
            "customer_id": customer["id"],
            "currency": "EUR",
            "items": [{"product_id": product["id"], "quantity": 2}],
        },
    )

    # Synchronize both workers right after the initial pre-check so both hit the DB constraint.
    original_find = order_service.find_idempotency_record
    precheck_barrier = threading.Barrier(2)
    seen_threads: set[int] = set()
    lock = threading.Lock()

    def synchronized_find(db, organization_id, user_id, key):
        record = original_find(db, organization_id, user_id, key)
        if key == "concurrent-mismatch-key":
            tid = threading.get_ident()
            with lock:
                first_call = tid not in seen_threads
                seen_threads.add(tid)
            if first_call:
                precheck_barrier.wait(timeout=5)
        return record

    monkeypatch.setattr(order_service, "find_idempotency_record", synchronized_find)

    def send(body):
        with TestClient(app) as independent_client:
            return independent_client.post("/api/v1/orders", json=body, headers=headers)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send, payloads))

    assert sorted(r.status_code for r in responses) == [201, 409]
    winner = next(r for r in responses if r.status_code == 201)
    loser = next(r for r in responses if r.status_code == 409)
    assert loser.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 1
        assert db.scalar(select(func.count()).select_from(OrderItem)) == 1
        assert db.scalar(select(func.count()).select_from(AuditLog)) == 1
        records = db.scalars(
            select(IdempotencyRecord).where(IdempotencyRecord.key == "concurrent-mismatch-key")
        ).all()
    assert len(records) == 1
    assert str(records[0].order_id) == winner.json()["id"]


def test_concurrent_order_creation_different_keys_equivalent_payloads_creates_two_orders(
    client, owner
):
    customer, product = create_customer_product(client, owner, sku="IDEMPOTENCY-DIFF-KEYS")
    body = {
        "customer_id": customer["id"],
        "currency": "CHF",
        "items": [{"product_id": product["id"], "quantity": 1}],
    }
    barrier = threading.Barrier(2)

    def send(key):
        with TestClient(app) as independent_client:
            barrier.wait(timeout=5)
            return independent_client.post(
                "/api/v1/orders", json=body, headers={**owner, "Idempotency-Key": key}
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send, ("diff-key-1", "diff-key-2")))

    assert [r.status_code for r in responses] == [201, 201]
    order_ids = {r.json()["id"] for r in responses}
    assert len(order_ids) == 2

    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 2
        assert db.scalar(select(func.count()).select_from(IdempotencyRecord)) == 2
        assert db.scalar(select(func.count()).select_from(AuditLog)) == 2


def test_concurrent_order_creation_same_key_across_organizations_is_isolated(client, owner):
    other_tokens = client.post(
        "/api/v1/auth/register",
        json={
            "organization_name": "Beta Org",
            "organization_slug": "beta-org",
            "email": "owner@beta.example.com",
            "password": "correct-horse-battery-staple",
        },
    ).json()
    other_owner = {"Authorization": f"Bearer {other_tokens['access_token']}"}

    c1, p1 = create_customer_product(client, owner, sku="ORG-A-SKU")
    c2, p2 = create_customer_product(client, other_owner, sku="ORG-B-SKU")
    shared_key = "shared-org-idempotency-key"
    requests_spec = (
        (
            {**owner, "Idempotency-Key": shared_key},
            {
                "customer_id": c1["id"],
                "currency": "CHF",
                "items": [{"product_id": p1["id"], "quantity": 1}],
            },
        ),
        (
            {**other_owner, "Idempotency-Key": shared_key},
            {
                "customer_id": c2["id"],
                "currency": "EUR",
                "items": [{"product_id": p2["id"], "quantity": 2}],
            },
        ),
    )
    barrier = threading.Barrier(2)

    def send(spec):
        req_headers, body = spec
        with TestClient(app) as independent_client:
            barrier.wait(timeout=5)
            return independent_client.post("/api/v1/orders", json=body, headers=req_headers)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send, requests_spec))

    assert [r.status_code for r in responses] == [201, 201]
    first_order, second_order = responses[0].json(), responses[1].json()
    assert first_order["id"] != second_order["id"]
    assert first_order["organization_id"] != second_order["organization_id"]
    assert client.get(f"/api/v1/orders/{second_order['id']}", headers=owner).status_code == 404
    assert client.get(f"/api/v1/orders/{first_order['id']}", headers=other_owner).status_code == 404

    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 2
        records = db.scalars(
            select(IdempotencyRecord).where(IdempotencyRecord.key == shared_key)
        ).all()
    assert len(records) == 2
    assert {r.organization_id for r in records} == {
        uuid.UUID(first_order["organization_id"]),
        uuid.UUID(second_order["organization_id"]),
    }


def test_concurrent_multi_product_confirmation_in_reverse_order_never_oversells(client, owner):
    customer, first_product = create_customer_product(client, owner, sku="LOCK-ORDER-A", stock=1)
    second_product = client.post(
        "/api/v1/products",
        json={
            "sku": "LOCK-ORDER-B",
            "name": "Product LOCK-ORDER-B",
            "unit_price_cents": 700,
            "stock_quantity": 1,
        },
        headers=owner,
    ).json()

    first_order = client.post(
        "/api/v1/orders",
        json={
            "customer_id": customer["id"],
            "currency": "CHF",
            "items": [
                {"product_id": first_product["id"], "quantity": 1},
                {"product_id": second_product["id"], "quantity": 1},
            ],
        },
        headers={**owner, "Idempotency-Key": "lock-order-1"},
    ).json()
    second_order = client.post(
        "/api/v1/orders",
        json={
            "customer_id": customer["id"],
            "currency": "CHF",
            "items": [
                {"product_id": second_product["id"], "quantity": 1},
                {"product_id": first_product["id"], "quantity": 1},
            ],
        },
        headers={**owner, "Idempotency-Key": "lock-order-2"},
    ).json()

    barrier = threading.Barrier(2)

    def confirm(order):
        with TestClient(app) as independent_client:
            barrier.wait(timeout=5)
            return independent_client.post(
                f"/api/v1/orders/{order['id']}/confirm",
                json={"version": order["version"]},
                headers=owner,
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(confirm, (first_order, second_order)))

    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    loser_resp = next(r for r in responses if r.status_code == 409)
    assert loser_resp.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    loser_id = second_order["id"] if winner["id"] == first_order["id"] else first_order["id"]

    with SessionLocal() as db:
        prod_a = db.get(Product, uuid.UUID(first_product["id"]))
        prod_b = db.get(Product, uuid.UUID(second_product["id"]))
        assert prod_a.stock_quantity == 0
        assert prod_b.stock_quantity == 0
        db_winner = db.get(Order, uuid.UUID(winner["id"]))
        db_loser = db.get(Order, uuid.UUID(loser_id))
        assert db_winner.status == OrderStatus.confirmed
        assert db_winner.version == 2
        assert db_loser.status == OrderStatus.draft
        assert db_loser.version == 1
        deliveries = db.scalars(select(OrderDelivery)).all()
        assert len(deliveries) == 1
        assert str(deliveries[0].order_id) == winner["id"]
        exceptions = db.scalars(select(OrderException)).all()
        assert len(exceptions) == 1
        assert str(exceptions[0].order_id) == loser_id
        assert exceptions[0].kind == "insufficient_stock"


def test_multi_item_shortage_rolls_back_all_inventory_and_order_mutations(client, owner):
    customer, first_product = create_customer_product(client, owner, sku="ROLLBACK-A", stock=5)
    second_product = client.post(
        "/api/v1/products",
        json={
            "sku": "ROLLBACK-B",
            "name": "Product ROLLBACK-B",
            "unit_price_cents": 300,
            "stock_quantity": 1,
        },
        headers=owner,
    ).json()
    order = client.post(
        "/api/v1/orders",
        json={
            "customer_id": customer["id"],
            "currency": "CHF",
            "items": [
                {"product_id": first_product["id"], "quantity": 3},
                {"product_id": second_product["id"], "quantity": 2},
            ],
        },
        headers={**owner, "Idempotency-Key": "multi-item-rollback"},
    ).json()

    response = client.post(
        f"/api/v1/orders/{order['id']}/confirm",
        json={"version": order["version"]},
        headers=owner,
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "INSUFFICIENT_STOCK"

    with SessionLocal() as db:
        assert db.get(Product, uuid.UUID(first_product["id"])).stock_quantity == 5
        assert db.get(Product, uuid.UUID(second_product["id"])).stock_quantity == 1
        stored = db.get(Order, uuid.UUID(order["id"]))
        assert stored.status == OrderStatus.draft
        assert stored.version == 1
        assert db.scalar(select(func.count()).select_from(OrderDelivery)) == 0
        actions = db.scalars(
            select(AuditLog.action)
            .where(AuditLog.entity_id == stored.id)
            .order_by(AuditLog.created_at)
        ).all()
        assert actions == ["created", "exception_opened"]


def test_concurrent_cancellation_restores_stock_once_and_rejects_stale_version(client, owner):
    customer, product = create_customer_product(client, owner, sku="CANCEL-RACE", stock=5)
    order = create_order(client, owner, customer["id"], product["id"], quantity=3, key="cancel-1")
    confirmed = client.post(
        f"/api/v1/orders/{order['id']}/confirm",
        json={"version": order["version"]},
        headers=owner,
    ).json()
    assert confirmed["status"] == "confirmed"

    barrier = threading.Barrier(2)

    def cancel():
        with TestClient(app) as independent_client:
            barrier.wait(timeout=5)
            return independent_client.post(
                f"/api/v1/orders/{confirmed['id']}/cancel",
                json={"version": confirmed["version"]},
                headers=owner,
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: cancel(), range(2)))

    assert sorted(r.status_code for r in responses) == [200, 409]
    rejected = next(r for r in responses if r.status_code == 409)
    assert rejected.json()["error"]["code"] == "OPTIMISTIC_LOCK_CONFLICT"

    with SessionLocal() as db:
        assert db.get(Product, uuid.UUID(product["id"])).stock_quantity == 5
        stored = db.get(Order, uuid.UUID(confirmed["id"]))
        assert stored.status == OrderStatus.cancelled
        assert stored.version == 3
        cancel_audits = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == stored.id,
                AuditLog.action == "status_changed",
            )
        ).all()
        assert len(cancel_audits) == 2


def test_cross_tenant_order_and_inventory_mutations_leave_state_unchanged(client, owner):
    customer, product = create_customer_product(client, owner, sku="TENANT-MUTATE", stock=4)
    order = create_order(client, owner, customer["id"], product["id"], quantity=2, key="tenant-1")
    other_tokens = client.post(
        "/api/v1/auth/register",
        json={
            "organization_name": "Intruder Org",
            "organization_slug": "intruder-org",
            "email": "owner@intruder.example.com",
            "password": "correct-horse-battery-staple",
        },
    ).json()
    other = {"Authorization": f"Bearer {other_tokens['access_token']}"}

    responses = [
        client.patch(
            f"/api/v1/orders/{order['id']}",
            json={"version": order["version"], "currency": "EUR"},
            headers=other,
        ),
        client.post(
            f"/api/v1/orders/{order['id']}/reserve",
            json={"version": order["version"], "ttl_seconds": 60},
            headers=other,
        ),
        client.post(
            f"/api/v1/orders/{order['id']}/confirm",
            json={"version": order["version"]},
            headers=other,
        ),
        client.post(
            f"/api/v1/orders/{order['id']}/cancel",
            json={"version": order["version"]},
            headers=other,
        ),
        client.post(
            f"/api/v1/products/{product['id']}/stock-adjustments",
            json={"quantity_delta": -1, "reason": "unauthorized"},
            headers=other,
        ),
    ]
    for response in responses:
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

    with SessionLocal() as db:
        assert db.get(Product, uuid.UUID(product["id"])).stock_quantity == 4
        stored = db.get(Order, uuid.UUID(order["id"]))
        assert stored.status == OrderStatus.draft
        assert stored.version == 1
        assert stored.currency == "USD"
        assert db.scalar(select(func.count()).select_from(AuditLog)) == 1
