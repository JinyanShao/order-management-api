from collections import deque
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select, update

from order_api.core.config import Settings, get_settings
from order_api.core.database import engine
from order_api.middleware import public_demo
from order_api.models import Organization


def test_demo_page_is_available(client):
    response = client.get("/demo")

    assert response.status_code == 200
    assert "Run order workflow" in response.text
    assert "Order Control" in response.text


def test_last_item_demo_loads_its_client(client):
    page = client.get("/demo")
    assert 'id="run-race"' in page.text
    assert 'src="/demo/operations.js"' in page.text
    script = client.get("/demo/operations.js")
    assert script.status_code == 200
    assert "Promise.allSettled" in script.text


def test_public_demo_is_explicitly_opt_in():
    with pytest.raises(ValidationError, match=r"explicitly named \*_demo database"):
        Settings(
            public_demo=True,
            public_demo_database="orders_demo",
            database_url="postgresql+psycopg://orders:orders@localhost/orders",
            jwt_secret_key="a" * 32,
        )


def test_public_demo_rate_limits_writes_without_blocking_reads(monkeypatch):
    server = FastAPI()
    server.middleware("http")(public_demo.limit_public_demo)

    @server.api_route("/{path:path}", methods=["GET", "POST", "DELETE"])
    def visible(path: str):
        return {"path": path}

    monkeypatch.setattr(public_demo, "_writes", deque())
    monkeypatch.setattr(public_demo, "_LAST_MINUTE_CAP", 2)
    clock = [100.0]
    monkeypatch.setattr(public_demo, "monotonic", lambda: clock[0])
    with TestClient(server) as demo:
        assert demo.post("/api/v1/users", json={}).status_code == 403
        assert demo.delete("/api/v1/orders/1").status_code == 403
        assert demo.post("/api/v1/orders", content="x" * 4097).status_code == 413
        assert not public_demo.public_demo_is_active()
        for _ in range(2):
            assert demo.post("/api/v1/orders", json={}).status_code == 200
        assert public_demo.public_demo_is_active()
        assert demo.post("/api/v1/orders", json={}).status_code == 429
        assert demo.get("/demo").status_code == 200
        clock[0] += 100
        assert not public_demo.public_demo_is_active()
        assert demo.post("/api/v1/orders", json={}).status_code == 200


def test_public_demo_accepts_only_synthetic_signups(client, owner, monkeypatch):
    flags = get_settings()
    monkeypatch.setattr(flags, "public_demo", True)
    name = "race-0123456789ab"
    signup = {
        "organization_name": "Race lab",
        "organization_slug": name,
        "email": "race+0123456789ab@demo.example.com",
        "password": "only-for-synthetic-users",
    }
    denied = client.post("/api/v1/auth/register", json={**signup, "email": "person@example.org"})
    assert denied.status_code == 403
    assert client.post("/api/v1/auth/register", json=signup).status_code == 201

    with engine.begin() as connection:
        connection.execute(
            update(Organization).values(created_at=datetime.now(UTC) - timedelta(days=2))
        )
    monkeypatch.setattr(public_demo, "_last_cleanup", None)
    monkeypatch.setattr(flags, "public_demo_database", engine.url.database)
    public_demo.remove_old_demo_workspaces()

    with engine.connect() as connection:
        assert connection.execute(select(Organization.slug)).scalars().all() == ["acme"]
