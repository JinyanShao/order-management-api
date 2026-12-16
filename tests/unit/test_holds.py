from datetime import UTC, datetime, timedelta

from order_api.models import Order
from order_api.services.orders import is_live


def test_hold_deadline_is_exclusive():
    at = datetime.now(UTC)
    order = Order(reservation_status="held", reservation_expires_at=at)
    assert is_live(order, at - timedelta(microseconds=1))
    assert not is_live(order, at)
    order.reservation_status = "released"
    assert not is_live(order, at - timedelta(seconds=1))
