import uuid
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


@pytest.mark.alembic_schema
def test_empty_database_reproduces_v1_schema_upgrades_with_data_and_round_trips():
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))

    # 0001_initial must create only frozen v1 tables, not live v2 tables or columns.
    command.upgrade(config, "0001_initial")
    with engine.connect() as connection:
        inspector = inspect(connection)
        tables_v1 = set(inspector.get_table_names())
        assert tables_v1 == {
            "alembic_version",
            "organizations",
            "users",
            "customers",
            "products",
            "orders",
            "order_items",
            "audit_logs",
            "refresh_tokens",
            "idempotency_records",
        }
        order_columns = {col["name"] for col in inspector.get_columns("orders")}
        assert "reservation_status" not in order_columns
        assert "reservation_expires_at" not in order_columns
        actor_col = next(
            col for col in inspector.get_columns("audit_logs") if col["name"] == "actor_id"
        )
        assert actor_col["nullable"] is False

    # Upgrade to v1 final (0002_constraints), seed genuine v1 rows, then upgrade to v2 head.
    command.upgrade(config, "0002_constraints")
    org_id, user_id, customer_id, order_id = (uuid.uuid4() for _ in range(4))
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO organizations (id, name, slug) VALUES (:id, 'V1 Org', 'v1-org')"),
            {"id": org_id},
        )
        connection.execute(
            text(
                "INSERT INTO users (id, organization_id, email, password_hash, role, is_active) "
                "VALUES (:id, :org_id, 'owner@v1.example.com', 'hash', 'owner', true)"
            ),
            {"id": user_id, "org_id": org_id},
        )
        connection.execute(
            text(
                "INSERT INTO customers (id, organization_id, name) "
                "VALUES (:id, :org_id, 'V1 Buyer')"
            ),
            {"id": customer_id, "org_id": org_id},
        )
        connection.execute(
            text(
                "INSERT INTO orders "
                "(id, organization_id, customer_id, status, currency, "
                "total_amount_cents, version, created_by) "
                "VALUES (:id, :org_id, :customer_id, 'confirmed', 'CHF', 1500, 2, :user_id)"
            ),
            {
                "id": order_id,
                "org_id": org_id,
                "customer_id": customer_id,
                "user_id": user_id,
            },
        )

    command.upgrade(config, "head")
    command.check(config)

    with engine.connect() as connection:
        inspector = inspect(connection)
        assert {"order_exceptions", "order_deliveries", "delivery_attempts", "mock_receipts"} <= (
            set(inspector.get_table_names())
        )
        row = connection.execute(
            text(
                "SELECT status, currency, total_amount_cents, reservation_status "
                "FROM orders WHERE id = :id"
            ),
            {"id": order_id},
        ).one()
        assert row == ("confirmed", "CHF", 1500, None)

    # Full downgrade to base removes all application tables and custom enum types, then re-upgrades.
    command.downgrade(config, "base")
    with engine.connect() as connection:
        assert set(inspect(connection).get_table_names()) == {"alembic_version"}
        enums = connection.scalars(
            text(
                "SELECT typname FROM pg_type t "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typtype = 'e'"
            )
        ).all()
        assert enums == []

    command.upgrade(config, "head")
    command.check(config)
