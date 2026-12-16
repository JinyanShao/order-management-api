import uuid
from datetime import timedelta

import pytest

from order_api.core.database import SessionLocal
from order_api.models import Order
from order_api.repositories.inventory import database_time
from order_api.services.exceptions import detect_stalls

from .operations_helpers import action, race, user_headers
from .test_api import seed_order
from .test_auth_and_crud import register

API = "/api/v1/exceptions"


def task_for(client, owner):
    order, _ = seed_order(client, owner, stock=0)
    for call in ("reserve", "confirm"):
        response = action(client, owner, order, call)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    original = client.get(f"/api/v1/orders/{order['id']}", headers=owner).json()
    assert original == order
    queue = client.get(API + "?status=open", headers=owner).json()
    assert queue["total"] == 1
    task = queue["items"][0]
    assert task["kind"] == "insufficient_stock"
    assert task["severity"] == "high"
    assert task["details"]["requested"] == 3
    return task


@pytest.mark.alembic_schema
def test_shortage_once_and_employee_workflow(client, owner):
    staff = user_headers(client, owner, "staff")
    task = task_for(client, owner)
    path = f"{API}/{task['id']}"
    payload = {"reason": "  Customer accepted a substitute.  "}
    assert client.post(path + "/resolve", json=payload, headers=staff).status_code == 409
    claimed = client.post(path + "/claim", headers=staff).json()
    assert claimed["assigned_to"] == client.get("/api/v1/auth/me", headers=staff).json()["id"]
    assert claimed["status"] == "acknowledged"
    assert client.post(path + "/resolve", headers=owner, json=payload).status_code == 403
    assert client.post(path + "/resolve", headers=staff, json={"reason": "   "}).status_code == 422
    done = client.post(path + "/resolve", headers=staff, json=payload).json()
    assert done["status"] == "resolved"
    assert done["resolution"] == payload["reason"].strip()
    assert client.post(path + "/dismiss", headers=owner, json=payload).status_code == 409
    audit = client.get(
        f"/api/v1/orders/{task['order_id']}/audit-logs?sort=created_at", headers=owner
    ).json()
    events = [e for e in audit["items"] if e["changes"].get("exception_id") == task["id"]]
    assert [e["action"] for e in events] == [
        "exception_opened",
        "exception_acknowledged",
        "exception_resolved",
    ]
    assert events[-1]["actor_id"] == claimed["assigned_to"]
    assert events[-1]["changes"]["reason"] == done["resolution"]


def test_roles_and_tenant_boundary(client, owner):
    task = task_for(client, owner)
    viewer = user_headers(client, owner, "viewer")
    staff = user_headers(client, owner, "staff")
    other = {"Authorization": "Bearer " + register(client)["access_token"]}
    assert client.get(API, headers=other).json()["total"] == 0
    assert client.get(API, headers=viewer).status_code == 403
    path = f"{API}/{task['id']}"
    assert client.post(path + "/claim", headers=other).status_code == 404
    assert client.post(path + "/claim", headers=viewer).status_code == 403
    note = {"reason": "Duplicate contact"}
    assert client.post(path + "/dismiss", headers=staff, json=note).status_code == 403
    assert client.post(path + "/dismiss", headers=owner, json=note).json()["status"] == "dismissed"
    log = client.get("/api/v1/audit-logs?status=exception_dismissed", headers=owner).json()
    assert log["items"][0]["changes"]["exception_id"] == task["id"]


def test_parallel_claim_has_one_owner(client, owner):
    task = task_for(client, owner)
    staff = user_headers(client, owner, "staff")
    path = f"{API}/{task['id']}/claim"
    result = race(
        lambda: client.post(path, headers=owner), lambda: client.post(path, headers=staff)
    )
    assert sorted(r.status_code for r in result) == [200, 409]
    assert client.get(API + "?status=acknowledged", headers=staff).json()["total"] == 1


def test_stalled_order_scan_deduplicates_and_respects_closed_work(client, owner):
    def scan():
        with SessionLocal() as db:
            return detect_stalls(db)

    draft, _ = seed_order(client, owner)
    confirmed = action(client, owner, draft, "confirm").json()
    assert scan() == 0
    with SessionLocal() as db:
        db.get(Order, uuid.UUID(confirmed["id"])).updated_at = database_time(db) - timedelta(
            hours=25
        )
        db.commit()
    assert sorted(race(scan, scan)) == [0, 1]
    task = client.get(API + "?search=stalled", headers=owner).json()["items"][0]
    assert task["severity"] == "normal"
    assert task["details"]["status"] == "confirmed"
    assert (
        client.post(
            f"{API}/{task['id']}/dismiss", headers=owner, json={"reason": "Expected delay"}
        ).status_code
        == 200
    )
    assert scan() == 0
    assert client.get(API, headers=owner).json()["total"] == 1
