"""Coupon generation: the admin names the milestone, and each milestone gets one coupon.

n = 2 in these tests unless a test sets it.
"""

import re

import pytest
from sqlalchemy import func, select

from app.services.coupons import COUPON_GENERATION_LOCK


def error(response) -> dict:
    return response.json()["error"]


def generate(client, milestone: int):
    return client.post("/admin/coupons", json={"milestone_order_count": milestone})


def test_a_milestone_gets_a_coupon_with_the_configured_percent(client, coupon_config, place_order):
    coupon_config(every_n=2, percent_x=25)
    place_order()
    place_order()

    response = generate(client, 2)

    assert response.status_code == 201
    coupon = response.json()
    assert re.fullmatch(r"[A-Z2-9]{10}", coupon["code"])
    assert (coupon["milestone_order_count"], coupon["percent_off"]) == (2, 25)
    assert (coupon["status"], coupon["redeemed_at"], coupon["order_id"]) == (
        "AVAILABLE",
        None,
        None,
    )
    assert client.get("/admin/coupons").json() == [coupon]


def test_a_retry_returns_the_same_coupon(client, coupon_config, place_order):
    """A retry after a lost response gets the coupon the first call made, with 200,
    even when a later milestone is also open."""
    coupon_config(every_n=2)
    for _ in range(4):
        place_order()

    first = generate(client, 2)
    retry = generate(client, 2)

    assert (first.status_code, retry.status_code) == (201, 200)
    assert retry.json() == first.json()
    assert [c["milestone_order_count"] for c in client.get("/admin/coupons").json()] == [2]


def test_a_retry_after_n_changes_still_returns_the_coupon(client, coupon_config, place_order):
    coupon_config(every_n=2)
    for _ in range(4):
        place_order()
    coupon = generate(client, 4).json()

    coupon_config(every_n=3)
    retry = generate(client, 4)

    assert retry.status_code == 200
    assert retry.json() == coupon


def test_missed_milestones_can_be_claimed_in_any_order(client, coupon_config, place_order):
    coupon_config(every_n=2)
    for _ in range(5):
        place_order()

    responses = [generate(client, 4), generate(client, 2)]

    assert [r.status_code for r in responses] == [201, 201]
    assert [c["milestone_order_count"] for c in client.get("/admin/coupons").json()] == [2, 4]


def test_a_milestone_not_reached_is_409(client, coupon_config, place_order):
    coupon_config(every_n=2)
    for _ in range(3):
        place_order()

    response = generate(client, 4)

    assert response.status_code == 409
    assert error(response)["code"] == "MILESTONE_NOT_REACHED"
    assert error(response)["details"] == {"milestone_order_count": 4, "orders_placed": 3}
    assert client.get("/admin/coupons").json() == []


def test_a_number_that_is_not_a_milestone_is_422(client, coupon_config, place_order):
    coupon_config(every_n=2)
    for _ in range(4):
        place_order()

    response = generate(client, 3)

    assert response.status_code == 422
    assert error(response)["code"] == "INVALID_MILESTONE"
    assert error(response)["details"] == {"milestone_order_count": 3, "every_n": 2}


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"milestone_order_count": 0},
        {"milestone_order_count": "2"},
        {"milestone_order_count": 2.0},
        {"milestone_order_count": True},
        {"milestone_order_count": 2**31},
    ],
    ids=["no body", "missing", "zero", "string", "float", "bool", "too big"],
)
def test_invalid_request_is_422(client, body):
    response = client.post("/admin/coupons", json=body)

    assert response.status_code == 422
    assert error(response)["code"] == "VALIDATION_ERROR"


def test_a_generated_coupon_is_redeemed_at_checkout(client, coupon_config, place_order):
    coupon_config(every_n=2, percent_x=10)
    place_order()
    place_order()
    code = generate(client, 2).json()["code"]

    order = place_order(coupon_code=code.lower())

    assert (order["coupon_code"], order["discount_percent"]) == (code, 10)
    [coupon] = client.get("/admin/coupons").json()
    assert coupon["status"] == "REDEEMED"
    assert coupon["order_id"] == order["id"]
    assert coupon["redeemed_at"] is not None
    # A retry of the generation now returns the redeemed coupon, not a new one.
    assert generate(client, 2).json() == coupon


def test_concurrent_requests_for_one_milestone_make_one_coupon(
    client, db, coupon_config, place_order, race
):
    """Three requests for the same milestone at once: a request and its retries, say.

    The advisory lock makes them run one after another, and each one after the first sees
    the coupon and returns it. Without the lock, all three would find no coupon and insert,
    and the unique milestone column would refuse two of them with a 500.
    """
    coupon_config(every_n=2)
    for _ in range(2):
        place_order()

    db.execute(select(func.pg_advisory_xact_lock(COUPON_GENERATION_LOCK)))
    responses = race([("POST", "/admin/coupons", {"milestone_order_count": 2})] * 3)

    assert sorted(r.status_code for r in responses) == [200, 200, 201]
    assert len({r.json()["code"] for r in responses}) == 1
    assert len(client.get("/admin/coupons").json()) == 1


def test_config_shows_n_and_x(client, coupon_config):
    coupon_config(every_n=3, percent_x=15)

    response = client.get("/admin/config")

    assert response.status_code == 200
    assert response.json() == {"coupon_every_n": 3, "coupon_percent_x": 15}
