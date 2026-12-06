"""Coupon generation: one coupon per milestone, oldest milestone first. n = 2 in these tests."""

import re

from sqlalchemy import func, select

from app.services.coupons import COUPON_GENERATION_LOCK


def error(response) -> dict:
    return response.json()["error"]


def test_no_coupon_before_the_first_milestone(client, coupon_config, place_order):
    coupon_config(every_n=2)
    place_order()

    response = client.post("/admin/coupons")

    assert response.status_code == 409
    assert error(response)["code"] == "NO_ELIGIBLE_MILESTONE"
    assert error(response)["details"] == {"orders_placed": 1, "next_milestone": 2}
    assert client.get("/admin/coupons").json() == []


def test_a_milestone_gets_one_coupon_with_the_configured_percent(
    client, coupon_config, place_order
):
    coupon_config(every_n=2, percent_x=25)
    place_order()
    place_order()

    first = client.post("/admin/coupons")
    second = client.post("/admin/coupons")

    assert first.status_code == 201
    coupon = first.json()
    assert re.fullmatch(r"[A-Z2-9]{10}", coupon["code"])
    assert (coupon["milestone_order_count"], coupon["percent_off"]) == (2, 25)
    assert (coupon["status"], coupon["redeemed_at"], coupon["order_id"]) == (
        "AVAILABLE",
        None,
        None,
    )
    assert second.status_code == 409
    assert error(second)["details"] == {"orders_placed": 2, "next_milestone": 4}
    assert client.get("/admin/coupons").json() == [coupon]


def test_missed_milestones_are_claimed_oldest_first(client, coupon_config, place_order):
    coupon_config(every_n=2)
    for _ in range(5):
        place_order()

    responses = [client.post("/admin/coupons") for _ in range(3)]

    assert [r.status_code for r in responses] == [201, 201, 409]
    assert [r.json()["milestone_order_count"] for r in responses[:2]] == [2, 4]
    assert error(responses[2])["details"] == {"orders_placed": 5, "next_milestone": 6}


def test_a_generated_coupon_is_redeemed_at_checkout(client, coupon_config, place_order):
    coupon_config(every_n=2, percent_x=10)
    place_order()
    place_order()
    code = client.post("/admin/coupons").json()["code"]

    order = place_order(coupon_code=code.lower())

    assert (order["coupon_code"], order["discount_percent"]) == (code, 10)
    [coupon] = client.get("/admin/coupons").json()
    assert coupon["status"] == "REDEEMED"
    assert coupon["order_id"] == order["id"]
    assert coupon["redeemed_at"] is not None


def test_concurrent_generation_gives_each_milestone_one_coupon(
    client, db, coupon_config, place_order, race
):
    """Two milestones are open and two administrators generate at once.

    The advisory lock makes the second wait for the first, and then see its coupon, so the
    two get milestones 2 and 4. With one open milestone this test would pass even without
    the lock (the unique milestone column refuses the duplicate), so it uses two. Without
    the lock, both would pick milestone 2 and one request would fail.
    """
    coupon_config(every_n=2)
    for _ in range(4):
        place_order()

    db.execute(select(func.pg_advisory_xact_lock(COUPON_GENERATION_LOCK)))
    responses = race([("POST", "/admin/coupons", None)] * 2)

    assert [r.status_code for r in responses] == [201, 201]
    assert sorted(r.json()["milestone_order_count"] for r in responses) == [2, 4]
    assert len(client.get("/admin/coupons").json()) == 2
