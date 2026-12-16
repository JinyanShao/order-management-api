from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import inspect, text

from alembic import command

from order_api.core.database import engine


@pytest.mark.alembic_schema
def test_order_workflow_uses_alembic_created_schema(client, owner):
    with engine.connect() as connection:
        version = connection.scalar(text("SELECT version_num FROM alembic_version"))
    assert version == "0005_outbox"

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

    # Preserve existing business rows through an actual pre-V2 -> V2 upgrade.
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    command.downgrade(config, "0002_constraints")
    saved_order = text("SELECT status, total_amount_cents FROM orders WHERE id = :id")
    params = {"id": order.json()["id"]}
    with engine.connect() as connection:
        version = connection.scalar(text("SELECT version_num FROM alembic_version"))
        assert version == "0002_constraints"
        assert not inspect(connection).has_table("order_deliveries")
        before = connection.execute(saved_order, params).one()

    command.upgrade(config, "head")

    with engine.connect() as connection:
        version = connection.scalar(text("SELECT version_num FROM alembic_version"))
        assert version == "0005_outbox"
        assert inspect(connection).has_table("order_deliveries")
        assert connection.execute(saved_order, params).one() == before

    existing = client.get(f"/api/v1/orders/{order.json()['id']}", headers=owner)
    assert existing.status_code == 200, existing.text
    assert existing.json()["status"] == "confirmed"
    stock = client.get(f"/api/v1/products/{product.json()['id']}", headers=owner)
    assert stock.json()["stock_quantity"] == 1
