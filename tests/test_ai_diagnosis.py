"""The order delay diagnosis and the guardrails: plain functions, no model.

The assistant explains these findings; it never computes them. So this is
where "order delays", "unassigned riders" and "stale rider location" are
tested for correctness.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.modules.ai.diagnosis import OrderSnapshot, diagnose
from app.modules.ai.guardrails import has_card_number, ungrounded_amounts
from app.modules.delivery.model import BatchStatus
from app.modules.delivery.progress import NOT_GROUPED, DeliveryProgress
from app.modules.orders.model import OrderStatus as S

IST = ZoneInfo("Asia/Kolkata")
T0 = datetime(2026, 12, 2, 13, 30, tzinfo=UTC)  # 7:00 PM in Chandigarh


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def snap(status: S, now_min: int, **kw) -> OrderSnapshot:
    base = dict(
        status=status,
        restaurant_name="Sharma Dhaba",
        avg_prep_minutes=20,
        created_at=T0,
        pay_by=at(10),
        accept_by=at(5),
        slot_start=at(30),
        slot_end=at(45),  # promised by 7:45 PM
        cancel_reason=None,
        paid=True,
        entered={S.PAID: at(1)},
        delivery=NOT_GROUPED,
        now=at(now_min),
        tz=IST,
    )
    base.update(kw)
    return OrderSnapshot(**base)


def codes(d) -> list[str]:
    return [f.code for f in d.findings]


def trip(**kw) -> DeliveryProgress:
    return replace(
        NOT_GROUPED, batch_status=BatchStatus.PENDING, batch_created_at=at(25), drops_in_trip=1, drop_number=1, **kw
    )


def test_a_restaurant_that_has_not_accepted_in_time():
    d = diagnose(snap(S.PAID, now_min=8))
    assert codes(d) == ["RESTAURANT_NOT_ACCEPTING"]
    assert "7:05 PM" in d.findings[0].text and "refund" in d.findings[0].text
    assert d.likely_cause == "RESTAURANT_NOT_ACCEPTING"
    assert d.options == ["cancel", "wait", "contact_support"]  # still customer-cancellable while PAID


def test_kitchen_on_track_and_kitchen_slow():
    on_track = diagnose(snap(S.PREPARING, now_min=20, entered={S.ACCEPTED: at(4)}))
    assert codes(on_track) == ["KITCHEN_ON_TRACK"] and on_track.likely_cause is None
    assert "7:24 PM" in on_track.findings[0].text  # started 7:04 + 20 minutes usual prep
    assert "cancel" not in on_track.options  # accepted: only support can cancel now

    slow = diagnose(snap(S.PREPARING, now_min=40, entered={S.ACCEPTED: at(4)}))
    assert codes(slow) == ["KITCHEN_SLOW"]
    assert "16 minutes past" in slow.findings[0].text  # ready expected 7:24, now 7:40
    assert slow.likely_cause == "KITCHEN_SLOW" and "contact_support" in slow.options


def test_ready_food_with_no_rider_yet():
    waiting = diagnose(snap(S.READY, now_min=36, entered={S.READY: at(24)}))
    assert codes(waiting) == ["NOT_GROUPED_YET"] and "12 minutes" in waiting.findings[0].text
    assert waiting.likely_cause == "NO_RIDER_YET"

    declined = diagnose(
        snap(S.READY, now_min=30, entered={S.READY: at(26)}, delivery=trip(offers_made=2, offers_declined=2))
    )
    assert codes(declined) == ["NO_RIDER_YET", "RIDERS_DECLINED"]
    assert "2 riders didn't take it" in declined.findings[1].text

    offered = diagnose(
        snap(S.READY, now_min=28, entered={S.READY: at(26)}, delivery=trip(offers_made=1, offer_waiting=True))
    )
    assert codes(offered) == ["OFFERED_TO_RIDER"] and offered.likely_cause is None


def test_late_on_the_road_with_a_shared_trip():
    d = diagnose(
        snap(
            S.OUT_FOR_DELIVERY,
            now_min=52,
            entered={S.OUT_FOR_DELIVERY: at(33)},
            delivery=replace(
                trip(), batch_status=BatchStatus.ASSIGNED, planned_arrival=at(44), drop_number=2, drops_in_trip=2
            ),
        )
    )
    # The promise comes first: it's what the customer cares about.
    assert codes(d) == ["PAST_PROMISED_TIME", "PICKED_UP", "PAST_PLANNED_ARRIVAL", "SHARED_TRIP"]
    assert d.is_late and d.minutes_late == 7 and d.promised_by_local == "7:45 PM"
    assert "8 minutes past" in d.findings[2].text
    assert "drop 2 of 2" in d.findings[3].text
    assert d.likely_cause == "RUNNING_LATE_ON_ROAD"


def test_stale_rider_location_is_for_admins_and_never_called_misconduct():
    progress = replace(trip(), batch_status=BatchStatus.ASSIGNED, planned_arrival=at(44), rider_last_seen_at=at(20))
    customer_view = diagnose(snap(S.OUT_FOR_DELIVERY, now_min=42, delivery=progress))
    assert "LOCATION_STALE" not in codes(customer_view)  # customers never get rider location data

    admin_view = diagnose(snap(S.OUT_FOR_DELIVERY, now_min=42, delivery=progress, for_admin=True))
    stale = next(f for f in admin_view.findings if f.code == "LOCATION_STALE")
    assert "22 minutes ago" in stale.text and "not evidence" in stale.text

    no_ping = diagnose(
        snap(S.OUT_FOR_DELIVERY, now_min=42, delivery=replace(progress, rider_last_seen_at=None), for_admin=True)
    )
    assert "NO_LOCATION" in codes(no_ping)


def test_delivered_on_time_late_and_ended_orders():
    on_time = diagnose(snap(S.DELIVERED, now_min=60, entered={S.DELIVERED: at(41)}))
    assert codes(on_time) == ["DELIVERED_ON_TIME"] and not on_time.is_late and on_time.options == []
    late = diagnose(snap(S.DELIVERED, now_min=60, entered={S.DELIVERED: at(53)}))
    assert codes(late) == ["DELIVERED_LATE"] and "8 minutes after" in late.findings[0].text

    cancelled = diagnose(snap(S.CANCELLED, now_min=9, cancel_reason="Ordered by mistake"))
    assert "Ordered by mistake" in cancelled.findings[0].text and "refunded" in cancelled.findings[0].text
    unpaid = diagnose(snap(S.CANCELLED, now_min=9, paid=False))
    assert "refunded" not in unpaid.findings[0].text


def test_card_numbers_are_recognised_but_order_details_are_not():
    assert has_card_number("my card is 4111 1111 1111 1111")  # a valid (test) card number
    assert has_card_number("4111-1111-1111-1111 exp 12/29")
    assert not has_card_number("call me on +91 98765 43210")
    assert not has_card_number("order 1234567890123 total 318.50")  # 13 digits, fails the checksum


def test_every_rupee_amount_must_come_from_a_tool():
    facts = ['{"data": {"total_rupees": "318.50", "discount_rupees": "40.00"}}']
    assert ungrounded_amounts("Your total was ₹318.50 after a ₹40 discount.", facts) == []
    assert ungrounded_amounts("Your bill was Rs. 1,250 in total", facts) == ["1,250"]
    assert ungrounded_amounts("We'll refund 300 rupees.", facts) == ["300"]
    assert ungrounded_amounts("It is 12 minutes late.", facts) == []  # minutes aren't money
