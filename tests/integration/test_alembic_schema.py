import pytest
from sqlalchemy import text

from order_api.core.database import engine


@pytest.mark.alembic_schema
def test_order_workflow_uses_alembic_created_schema(client, owner):
    with engine.connect() as connection:
        version = connection.scalar(text("SELECT version_num FROM alembic_version"))
    assert version == "0002_constraints"

    customer = client.post("/api/v1/customers", json={"name": "Migration Buyer"}, headers=owner)
    assert customer.status_code == 201, customer.text
    product = client.post(
        "/api/v1/products",
        json={
            "sku": "MIGRATION-WIDGET",
            "name": "Migration Widget",
            "unit_price_cents": 1250,
            "stock_quantity": 2,
        },
        headers=owner,
    )
    assert product.status_code == 201, product.text
    order = client.post(
        "/api/v1/orders",
        json={
            "customer_id": customer.json()["id"],
            "currency": "CHF",
            "items": [{"product_id": product.json()["id"], "quantity": 1}],
        },
        headers={**owner, "Idempotency-Key": "alembic-schema-order"},
    )
    assert order.status_code == 201, order.text

    confirmed = client.post(
        f"/api/v1/orders/{order.json()['id']}/confirm",
        json={"version": order.json()["version"]},
        headers=owner,
    )
    assert confirmed.status_code == 200, confirmed.text
    stock = client.get(f"/api/v1/products/{product.json()['id']}", headers=owner)
    assert stock.json()["stock_quantity"] == 1
