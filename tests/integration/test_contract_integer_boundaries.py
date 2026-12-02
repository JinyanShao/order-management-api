"""Regression coverage for integer storage boundaries and the public error contract.

PostgreSQL stores these application fields as 32-bit INTEGER values. Requests and
derived amounts must therefore stay within [-2**31, 2**31 - 1].  Requests that
cannot be represented are rejected explicitly instead of surfacing as a database
error, and failed operations leave no partial order, stock, or audit changes.
"""

import uuid

import pytest
from sqlalchemy import func, select

from order_api.core.database import SessionLocal
from order_api.models import AuditLog, IdempotencyRecord, Order, OrderItem

PG_INT_MAX = 2**31 - 1
PG_INT_MIN = -(2**31)


def create_product(client, owner, *, unit_price=100, stock=10, sku=None):
    response = client.post(
        "/api/v1/products",
        json={
            "sku": sku or f"BOUNDARY-{uuid.uuid4()}",
            "name": "Boundary product",
            "unit_price_cents": unit_price,
            "stock_quantity": stock,
        },
        headers=owner,
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_customer(client, owner):
    response = client.post("/api/v1/customers", json={"name": "Boundary buyer"}, headers=owner)
    assert response.status_code == 201, response.text
    return response.json()


def create_order(client, owner, customer_id, items, *, key=None):
    return client.post(
        "/api/v1/orders",
        json={"customer_id": customer_id, "currency": "USD", "items": items},
        headers={**owner, "Idempotency-Key": key or str(uuid.uuid4())},
    )


def assert_error(response, status_code, code):
    assert response.status_code == status_code, response.text
    body = response.json()
    assert body["error"]["code"] == code
    assert set(body["error"]) == {"code", "message", "details", "request_id"}
    return body["error"]


def database_counts():
    with SessionLocal() as db:
        return {
            "orders": db.scalar(select(func.count()).select_from(Order)),
            "items": db.scalar(select(func.count()).select_from(OrderItem)),
            "audits": db.scalar(select(func.count()).select_from(AuditLog)),
            "idempotency": db.scalar(select(func.count()).select_from(IdempotencyRecord)),
        }


@pytest.mark.parametrize("path", ["/api/v1/audit-logs", "/api/v1/orders/{order_id}/audit-logs"])
def test_audit_authentication_contract(client, path):
    response = client.get(path.replace("{order_id}", str(uuid.uuid4())))
    assert_error(response, 401, "AUTHENTICATION_REQUIRED")
    schema = client.get("/openapi.json")
    assert schema.status_code == 200, schema.text
    operation = schema.json()["paths"][path]["get"]
    assert operation["responses"]["401"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }


def test_openapi_documents_the_error_envelope_for_protected_operations(client):
    schema = client.get("/openapi.json").json()
    error_ref = "#/components/schemas/ErrorResponse"
    protected_operations = 0
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            if method not in {"get", "post", "patch", "delete"}:
                continue
            if operation.get("security"):
                protected_operations += 1
                assert "401" in operation["responses"], f"{method.upper()} {path}"
                assert (
                    operation["responses"]["401"]["content"]["application/json"]["schema"]["$ref"]
                    == error_ref
                ), f"{method.upper()} {path}"
            if "422" in operation["responses"]:
                assert (
                    operation["responses"]["422"]["content"]["application/json"]["schema"]["$ref"]
                    == error_ref
                ), f"{method.upper()} {path}"
    assert protected_operations >= 20
    assert "HTTPValidationError" not in schema["components"]["schemas"]
    ready = schema["paths"]["/ready"]["get"]["responses"]["503"]
    assert ready["content"]["application/json"]["schema"]["$ref"] == error_ref


def test_validation_response_matches_the_documented_error_envelope(client, owner):
    schema = client.get("/openapi.json").json()
    detail = schema["components"]["schemas"]["ErrorDetail"]
    response = client.post(
        "/api/v1/products",
        json={"sku": "OVERFLOW", "name": "Overflow", "unit_price_cents": PG_INT_MAX + 1},
        headers=owner,
    )
    body = assert_error(response, 422, "VALIDATION_ERROR")
    assert set(detail["required"]) == set(body)
    assert isinstance(body["details"], list)


@pytest.mark.parametrize("field", ["unit_price_cents", "stock_quantity"])
def test_product_create_rejects_integer_overflow(client, owner, field):
    payload = {
        "sku": f"REG-{uuid.uuid4()}",
        "name": "Boundary test",
        "unit_price_cents": 100,
        "stock_quantity": 1,
    }
    payload[field] = PG_INT_MAX + 1
    response = client.post("/api/v1/products", json=payload, headers=owner)
    assert_error(response, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("field", ["unit_price_cents", "stock_quantity"])
def test_product_accepts_integer_maximum(client, owner, field):
    payload = {
        "sku": f"REG-{uuid.uuid4()}",
        "name": "Boundary test",
        "unit_price_cents": 100,
        "stock_quantity": 1,
    }
    payload[field] = PG_INT_MAX
    response = client.post("/api/v1/products", json=payload, headers=owner)
    assert response.status_code == 201, response.text
    assert response.json()[field] == PG_INT_MAX


def test_patch_rejects_out_of_range_price_without_mutation(client, owner):
    product = create_product(client, owner, unit_price=1)
    path = f"/api/v1/products/{product['id']}"
    response = client.patch(path, json={"unit_price_cents": PG_INT_MAX + 1}, headers=owner)
    assert_error(response, 422, "VALIDATION_ERROR")
    assert client.get(path, headers=owner).json()["unit_price_cents"] == 1


@pytest.mark.parametrize("delta", [PG_INT_MAX + 1, PG_INT_MIN - 1])
def test_stock_adjustment_rejects_out_of_range_delta(client, owner, delta):
    product = create_product(client, owner)
    path = f"/api/v1/products/{product['id']}"
    response = client.post(
        f"{path}/stock-adjustments",
        json={"quantity_delta": delta, "reason": "Boundary test"},
        headers=owner,
    )
    assert_error(response, 422, "VALIDATION_ERROR")
    assert client.get(path, headers=owner).json()["stock_quantity"] == 10


def test_stock_adjustment_result_overflow_rolls_back(client, owner):
    product = create_product(client, owner, stock=PG_INT_MAX)
    path = f"/api/v1/products/{product['id']}"
    response = client.post(
        f"{path}/stock-adjustments",
        json={"quantity_delta": 1, "reason": "Overflow"},
        headers=owner,
    )
    error = assert_error(response, 409, "RESOURCE_CONFLICT")
    assert error["details"]["max"] == PG_INT_MAX
    assert client.get(path, headers=owner).json()["stock_quantity"] == PG_INT_MAX
    assert client.get("/api/v1/audit-logs", headers=owner).json()["total"] == 0


def test_stock_adjustment_accepts_exact_int32_boundaries(client, owner):
    product = create_product(client, owner, stock=1)
    path = f"/api/v1/products/{product['id']}"
    raised = client.post(
        f"{path}/stock-adjustments",
        json={"quantity_delta": PG_INT_MAX - 1, "reason": "Raise to max"},
        headers=owner,
    )
    assert raised.status_code == 200, raised.text
    assert raised.json()["stock_quantity"] == PG_INT_MAX
    lowered = client.post(
        f"{path}/stock-adjustments",
        json={"quantity_delta": -PG_INT_MAX, "reason": "Lower to zero"},
        headers=owner,
    )
    assert lowered.status_code == 200, lowered.text
    assert lowered.json()["stock_quantity"] == 0


def test_stock_adjustment_cannot_make_stock_negative(client, owner):
    product = create_product(client, owner, stock=0)
    path = f"/api/v1/products/{product['id']}"
    response = client.post(
        f"{path}/stock-adjustments",
        json={"quantity_delta": PG_INT_MIN, "reason": "Negative"},
        headers=owner,
    )
    assert_error(response, 409, "RESOURCE_CONFLICT")
    assert client.get(path, headers=owner).json()["stock_quantity"] == 0


def test_order_line_total_overflow_rolls_back(client, owner):
    customer = create_customer(client, owner)
    product = create_product(client, owner, unit_price=PG_INT_MAX)
    response = create_order(
        client,
        owner,
        customer["id"],
        [{"product_id": product["id"], "quantity": 2}],
    )
    error = assert_error(response, 422, "VALIDATION_ERROR")
    assert error["details"]["max"] == PG_INT_MAX
    assert database_counts() == {"orders": 0, "items": 0, "audits": 0, "idempotency": 0}


def test_order_total_sum_overflow_rolls_back(client, owner):
    customer = create_customer(client, owner)
    first = create_product(client, owner, unit_price=1_500_000_000)
    second = create_product(client, owner, unit_price=1_500_000_000)
    response = create_order(
        client,
        owner,
        customer["id"],
        [
            {"product_id": first["id"], "quantity": 1},
            {"product_id": second["id"], "quantity": 1},
        ],
    )
    assert_error(response, 422, "VALIDATION_ERROR")
    assert database_counts() == {"orders": 0, "items": 0, "audits": 0, "idempotency": 0}


def test_add_item_total_overflow_rolls_back(client, owner):
    customer = create_customer(client, owner)
    first = create_product(client, owner, unit_price=1_500_000_000)
    second = create_product(client, owner, unit_price=1_500_000_000)
    created = create_order(
        client, owner, customer["id"], [{"product_id": first["id"], "quantity": 1}]
    )
    assert created.status_code == 201, created.text
    order = created.json()
    response = client.post(
        f"/api/v1/orders/{order['id']}/items?version={order['version']}",
        json={"product_id": second["id"], "quantity": 1},
        headers=owner,
    )
    assert_error(response, 422, "VALIDATION_ERROR")
    stored = client.get(f"/api/v1/orders/{order['id']}", headers=owner).json()
    assert stored["total_amount_cents"] == 1_500_000_000
    assert stored["version"] == order["version"]
    assert len(stored["items"]) == 1


def test_update_item_line_total_overflow_rolls_back(client, owner):
    customer = create_customer(client, owner)
    product = create_product(client, owner, unit_price=PG_INT_MAX)
    created = create_order(
        client, owner, customer["id"], [{"product_id": product["id"], "quantity": 1}]
    )
    order = created.json()
    item = order["items"][0]
    response = client.patch(
        f"/api/v1/orders/{order['id']}/items/{item['id']}",
        json={"quantity": 2, "version": order["version"]},
        headers=owner,
    )
    assert_error(response, 422, "VALIDATION_ERROR")
    stored = client.get(f"/api/v1/orders/{order['id']}", headers=owner).json()
    assert stored["total_amount_cents"] == PG_INT_MAX
    assert stored["version"] == order["version"]
    assert stored["items"][0]["quantity"] == 1


def test_cancel_stock_restore_overflow_rolls_back_every_item(client, owner):
    customer = create_customer(client, owner)
    first = create_product(client, owner, unit_price=1, stock=1)
    second = create_product(client, owner, unit_price=1, stock=1)
    created = create_order(
        client,
        owner,
        customer["id"],
        [
            {"product_id": first["id"], "quantity": 1},
            {"product_id": second["id"], "quantity": 1},
        ],
    )
    assert created.status_code == 201, created.text
    order = created.json()
    confirmed = client.post(
        f"/api/v1/orders/{order['id']}/confirm",
        json={"version": order["version"]},
        headers=owner,
    )
    assert confirmed.status_code == 200, confirmed.text
    confirmed_order = confirmed.json()

    for product, delta, expected in (
        (first, 100, 100),
        (second, PG_INT_MAX, PG_INT_MAX),
    ):
        response = client.post(
            f"/api/v1/products/{product['id']}/stock-adjustments",
            json={"quantity_delta": delta, "reason": "Prepare restore overflow"},
            headers=owner,
        )
        assert response.status_code == 200, response.text
        assert response.json()["stock_quantity"] == expected

    response = client.post(
        f"/api/v1/orders/{order['id']}/cancel",
        json={"version": confirmed_order["version"]},
        headers=owner,
    )
    error = assert_error(response, 409, "RESOURCE_CONFLICT")
    assert error["details"]["max"] == PG_INT_MAX

    assert (
        client.get(f"/api/v1/products/{first['id']}", headers=owner).json()["stock_quantity"] == 100
    )
    assert (
        client.get(f"/api/v1/products/{second['id']}", headers=owner).json()["stock_quantity"]
        == PG_INT_MAX
    )
    stored = client.get(f"/api/v1/orders/{order['id']}", headers=owner).json()
    assert stored["status"] == "confirmed"
    assert stored["version"] == confirmed_order["version"]
    audits = client.get(f"/api/v1/orders/{order['id']}/audit-logs", headers=owner).json()
    assert audits["total"] == 2


def test_confirm_and_cancel_at_stock_maximum(client, owner):
    customer = create_customer(client, owner)
    product = create_product(client, owner, unit_price=1, stock=PG_INT_MAX)
    created = create_order(
        client, owner, customer["id"], [{"product_id": product["id"], "quantity": PG_INT_MAX}]
    )
    assert created.status_code == 201, created.text
    order = created.json()
    assert order["total_amount_cents"] == PG_INT_MAX

    confirmed = client.post(
        f"/api/v1/orders/{order['id']}/confirm",
        json={"version": order["version"]},
        headers=owner,
    )
    assert confirmed.status_code == 200, confirmed.text
    assert (
        client.get(f"/api/v1/products/{product['id']}", headers=owner).json()["stock_quantity"] == 0
    )

    cancelled = client.post(
        f"/api/v1/orders/{order['id']}/cancel",
        json={"version": confirmed.json()["version"]},
        headers=owner,
    )
    assert cancelled.status_code == 200, cancelled.text
    assert (
        client.get(f"/api/v1/products/{product['id']}", headers=owner).json()["stock_quantity"]
        == PG_INT_MAX
    )


def test_order_mutation_int32_boundaries_are_validated(client, owner):
    customer = create_customer(client, owner)
    product = create_product(client, owner)
    created = create_order(
        client, owner, customer["id"], [{"product_id": product["id"], "quantity": 1}]
    )
    order = created.json()
    item_id = order["items"][0]["id"]
    out_of_range = PG_INT_MAX + 1

    responses = [
        client.post(
            f"/api/v1/orders/{order['id']}/items?version={out_of_range}",
            json={"product_id": product["id"], "quantity": 1},
            headers=owner,
        ),
        client.delete(
            f"/api/v1/orders/{order['id']}/items/{item_id}?version={out_of_range}",
            headers=owner,
        ),
        client.delete(f"/api/v1/orders/{order['id']}?version={out_of_range}", headers=owner),
        client.patch(
            f"/api/v1/orders/{order['id']}",
            json={"version": out_of_range},
            headers=owner,
        ),
        client.patch(
            f"/api/v1/orders/{order['id']}/items/{item_id}",
            json={"quantity": 2, "version": out_of_range},
            headers=owner,
        ),
        client.post(
            f"/api/v1/orders/{order['id']}/confirm",
            json={"version": out_of_range},
            headers=owner,
        ),
        client.post(
            f"/api/v1/orders/{order['id']}/cancel",
            json={"version": 0},
            headers=owner,
        ),
    ]
    for response in responses:
        assert_error(response, 422, "VALIDATION_ERROR")

    stored = client.get(f"/api/v1/orders/{order['id']}", headers=owner).json()
    assert stored["version"] == order["version"]
    assert stored["status"] == "draft"
    assert stored["total_amount_cents"] == order["total_amount_cents"]
    assert len(stored["items"]) == 1


def test_version_increment_limit_is_a_conflict_and_rolls_back(client, owner):
    customer = create_customer(client, owner)
    product = create_product(client, owner)
    created = create_order(
        client, owner, customer["id"], [{"product_id": product["id"], "quantity": 1}]
    )
    order = created.json()
    with SessionLocal() as db:
        stored = db.get(Order, uuid.UUID(order["id"]))
        stored.version = PG_INT_MAX
        db.commit()

    response = client.patch(
        f"/api/v1/orders/{order['id']}",
        json={"currency": "EUR", "version": PG_INT_MAX},
        headers=owner,
    )
    assert_error(response, 409, "RESOURCE_CONFLICT")
    stored = client.get(f"/api/v1/orders/{order['id']}", headers=owner).json()
    assert stored["version"] == PG_INT_MAX
    assert stored["currency"] == "USD"


def test_pagination_page_integer_boundary(client, owner):
    response = client.get(f"/api/v1/products?page={PG_INT_MAX + 1}", headers=owner)
    assert_error(response, 422, "VALIDATION_ERROR")
    accepted = client.get(f"/api/v1/products?page={PG_INT_MAX}&page_size=100", headers=owner)
    assert accepted.status_code == 200, accepted.text
