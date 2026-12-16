import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from order_api.core.database import SessionLocal
from order_api.models import Order
from order_api.repositories.inventory import database_time
from order_api.services.orders import expire_holds

from .operations_helpers import action, race, user_headers
from .test_api import seed_order
from .test_auth_and_crud import register
from .test_orders_extended import create_order


def availability(client, owner, product):
    return client.get(f"/api/v1/products/{product['id']}/availability", headers=owner).json()


def make_due(order):
    with SessionLocal() as db:
        db.get(Order, uuid.UUID(order["id"])).reservation_expires_at = database_time(
            db
        ) - timedelta(seconds=1)
        db.commit()


def sweep():
    with SessionLocal() as db:
        return expire_holds(db)


@pytest.mark.alembic_schema
def test_last_item_race_and_automatic_release(client, owner):
    first, product = seed_order(client, owner, stock=1, quantity=1)
    second = create_order(client, owner, first["customer_id"], product["id"])
    outcomes = race(
        lambda: action(client, owner, first, "reserve"),
        lambda: action(client, owner, second, "reserve"),
    )
    assert sorted(r.status_code for r in outcomes) == [200, 409]
    winner = next(r.json() for r in outcomes if r.status_code == 200)
    loser = second if first["id"] == winner["id"] else first
    assert winner["reservation_status"] == "held"
    assert availability(client, owner, product)["available"] == 0
    rejected = action(client, owner, loser, "confirm")
    assert rejected.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    assert rejected.json()["error"]["details"] == {"available": 0, "requested": 1}
    make_due(winner)
    # The clock, not worker scheduling, controls availability.
    assert availability(client, owner, product)["available"] == 1
    assert action(client, owner, winner, "confirm").json()["error"]["code"] == "RESERVATION_EXPIRED"
    assert action(client, owner, loser, "confirm").status_code == 200
    assert sorted(race(sweep, sweep)) == [0, 1]
    assert availability(client, owner, product)["stock_quantity"] == 0
    events = client.get(f"/api/v1/orders/{winner['id']}/audit-logs", headers=owner).json()["items"]
    assert [x["actor_id"] for x in events if x["action"] == "reservation_expired"] == [None]


def test_reserve_convert_cancel_once(client, owner):
    order, product = seed_order(client, owner, stock=3)
    held = action(client, owner, order, "reserve").json()
    assert action(client, owner, order, "reserve").status_code == 409
    assert action(client, owner, held, "reserve").status_code == 409
    assert (
        client.delete(
            f"/api/v1/orders/{order['id']}?version={held['version']}", headers=owner
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/v1/orders/{order['id']}/items/{order['items'][0]['id']}",
            headers=owner,
            json={"version": held["version"], "quantity": 1},
        ).status_code
        == 409
    )
    adjust = client.post(
        f"/api/v1/products/{product['id']}/stock-adjustments",
        headers=owner,
        json={"quantity_delta": -1, "reason": "count"},
    )
    assert adjust.status_code == 409
    confirmed = action(client, owner, held, "confirm").json()
    assert confirmed["reservation_status"] == "converted"
    assert availability(client, owner, product)["reserved"] == 0
    assert availability(client, owner, product)["stock_quantity"] == 0
    assert action(client, owner, held, "confirm").status_code == 409
    assert action(client, owner, confirmed, "cancel").status_code == 200
    assert availability(client, owner, product)["available"] == 3


def test_worker_skips_locked_order_and_expired_can_be_reserved_again(client, owner):
    order, product = seed_order(client, owner)
    held = action(client, owner, order, "reserve").json()
    make_due(held)
    with SessionLocal() as db:
        db.scalar(select(Order).where(Order.id == uuid.UUID(held["id"])).with_for_update())
        assert sweep() == 0
    assert sweep() == 1
    expired = client.get(f"/api/v1/orders/{order['id']}", headers=owner).json()
    assert expired["reservation_status"] == "expired"
    assert action(client, owner, expired, "confirm").status_code == 409
    fresh = action(client, owner, expired, "reserve").json()
    assert action(client, owner, fresh, "release").json()["reservation_status"] == "released"
    assert availability(client, owner, product)["available"] == 10


def test_reserve_races_unreserved_confirmation(client, owner):
    first, product = seed_order(client, owner, stock=1, quantity=1)
    second = create_order(client, owner, first["customer_id"], product["id"])
    results = race(
        lambda: action(client, owner, first, "reserve"),
        lambda: action(client, owner, second, "confirm"),
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    assert availability(client, owner, product)["available"] == 0


def test_reservation_authorization_ttl_and_cancel(client, owner):
    order, product = seed_order(client, owner)
    other = {"Authorization": "Bearer " + register(client)["access_token"]}
    viewer = user_headers(client, owner, "viewer")
    assert action(client, viewer, order, "reserve").status_code == 403
    assert action(client, other, order, "reserve").status_code == 404
    assert (
        client.get(f"/api/v1/products/{product['id']}/availability", headers=other).status_code
        == 404
    )
    for ttl in (4, 1801):
        assert action(client, owner, order, "reserve", ttl_seconds=ttl).status_code == 422
    held = action(client, owner, order, "reserve", ttl_seconds=5).json()
    assert action(client, owner, held, "cancel").json()["reservation_status"] == "released"
    assert availability(client, owner, product)["available"] == 10


def test_concurrent_conversion_and_release_share_one_version(client, owner):
    draft, product = seed_order(client, owner, stock=1, quantity=1)
    held = action(client, owner, draft, "reserve").json()
    conversion, release = race(
        lambda: action(client, owner, held, "confirm"),
        lambda: action(client, owner, held, "release"),
    )
    assert sorted((conversion.status_code, release.status_code)) == [200, 409]
    stock = availability(client, owner, product)
    assert stock["reserved"] == 0
    assert stock["available"] == stock["stock_quantity"] == int(release.status_code == 200)
