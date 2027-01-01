"""Rider help: a rider asks about their own pay, trip, account and offers.

The tools take no rider id (the rider is whoever is logged in), the sums match
the rider app's home screen, and the "why no offers" checks are the
dispatcher's own conditions, in order.
"""

from decimal import Decimal

from app.modules.ai import provider, rider_self
from app.modules.ai.tools.rider_self_tools import RIDER_HELP_TOOLS
from app.modules.delivery import presence, riders
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import change_status
from app.modules.users.model import Role
from tests import test_tracking
from tests.ai_fake import ScriptedModel, call, say
from tests.helpers import AT_RESTAURANT, go_online, rider_steps
from tests.test_ai_order_support import ask, login

A, sql = test_tracking.A, test_tracking.sql
dish, ready, on_trip = test_tracking.dish, test_tracking.ready, test_tracking.on_trip


def helper(client, headers, message, steps):
    model = ScriptedModel(steps)
    with provider.use_model(model):
        r = ask(client, headers, message, assistant="rider_help")
    return r, model


def delivered(db, ready, rider, days_ago: int = 0) -> Order:
    order = ready(A)
    rider_steps(db, order.id, rider)
    if days_ago:
        sql(db, f"UPDATE orders SET created_at = created_at - interval '{days_ago} days' WHERE id = :id", id=order.id)
    return db.get(Order, order.id, populate_existing=True)


# ---------- Pay ----------


def test_pay_today_matches_the_app_home_screen(db, ready, rider):
    a, b = delivered(db, ready, rider), delivered(db, ready, rider)
    out = rider_self.earnings(db, rider, "today")
    home = riders.my_day(db, rider)
    assert out["deliveries"] == home.deliveries_today == 2
    assert Decimal(out["earned_rupees"]) == home.earnings_today == a.rider_pay + b.rider_pay
    assert out["average_per_delivery_rupees"] == str(((a.rider_pay + b.rider_pay) / 2).quantize(Decimal("1")))
    assert out["pay_rule"] == {"base_per_delivery_rupees": "20", "per_km_rupees": "6"}


def test_week_and_month_count_the_right_days_and_only_this_rider(db, ready, rider, make_user):
    today_ = delivered(db, ready, rider)
    three = delivered(db, ready, rider, days_ago=3)
    delivered(db, ready, rider, days_ago=40)  # outside the month
    other = make_user(Role.RIDER)
    sql(db, "UPDATE rider_profiles SET is_online = false WHERE user_id = :id", id=rider.id)
    delivered(db, ready, other)  # someone else's
    week = rider_self.earnings(db, rider, "week")
    assert week["deliveries"] == 2
    assert Decimal(week["earned_rupees"]) == today_.rider_pay + three.rider_pay
    assert [d["deliveries"] for d in week["by_day"]] == [1, 1]  # newest day first
    assert rider_self.earnings(db, rider, "month")["deliveries"] == 2


def test_no_deliveries_yet_is_zero_not_an_error(db, rider):
    out = rider_self.earnings(db, rider, "today")
    assert (out["deliveries"], out["earned_rupees"], out["average_per_delivery_rupees"]) == (0, "0", None)


# ---------- The trip ----------


def test_next_step_follows_the_trip(db, rider, on_trip):
    out = rider_self.trip(db, rider)
    assert out["next_step"].startswith("Pick up at Sharma Dhaba")
    assert out["stops"][0]["deliver_to"] is None  # not needed until the food is on board
    change_status(db, on_trip.id, S.OUT_FOR_DELIVERY, rider)
    out = rider_self.trip(db, rider)
    assert out["next_step"].startswith("Deliver stop 1 to ") and out["stops"][0]["deliver_to"]


def test_no_trip_in_hand(db, rider):
    assert rider_self.trip(db, rider) == {"next_step": "You have no trip in hand.", "stops": [], "offer": None}


# ---------- Why no offers ----------


def checks(db, rider):
    return {c["check"]: c["ok"] for c in rider_self.why_no_offers(db, rider)["checks"]}


def test_why_no_offers_names_the_first_thing_to_fix(db, rider):
    rider_self.status(db, rider)  # the profile exists once the rider opens the app
    sql(db, "UPDATE rider_profiles SET account_status = 'PENDING_VERIFICATION'")
    out = rider_self.why_no_offers(db, rider)
    assert out["first_problem"] == "Account is active"
    assert out["checks"][0]["detail"].startswith("Your account is pending verification")
    sql(db, "UPDATE rider_profiles SET account_status = 'ACTIVE'")
    assert rider_self.why_no_offers(db, rider)["first_problem"] == "You're online"
    go_online(db, rider)
    out = rider_self.why_no_offers(db, rider)
    assert out["first_problem"] == "Packed food waiting near you"
    assert "Nothing packed within" in out["checks"][-1]["detail"]


def test_a_quiet_app_and_a_trip_in_hand_are_reasons_too(db, rider, on_trip):
    assert checks(db, rider)["No trip or offer in hand"] is False
    sql(db, "UPDATE rider_profiles SET last_seen_at = now() - interval '2 hours'")
    assert rider_self.why_no_offers(db, rider)["first_problem"] == "The app is reporting your location"


def test_food_waiting_nearby_passes_every_check(db, rider, ready):
    rider_self.status(db, rider)
    ready(A)  # packed before the rider comes online, so nobody has been offered it yet
    lat, lng = AT_RESTAURANT.lat, AT_RESTAURANT.lng
    sql(
        db,
        "UPDATE rider_profiles SET account_status = 'ACTIVE', is_online = true, last_seen_at = now(), "
        f"latitude = {lat}, longitude = {lng}",
    )
    presence.beat(rider.id)  # the app is open
    out = rider_self.why_no_offers(db, rider)
    assert out["first_problem"] is None, out
    assert out["checks"][-1]["detail"].startswith("1 pickup(s) within")


def test_an_offer_waiting_is_the_answer(db, rider, ready):
    go_online(db, rider)
    ready(A)  # dispatch offers it to the only free rider
    out = rider_self.why_no_offers(db, rider)
    assert out["first_problem"] == "No trip or offer in hand"
    assert out["checks"][3]["detail"] == "You have an offer waiting: answer it in the app."
    assert rider_self.trip(db, rider)["offer"]["restaurant"] == "Sharma Dhaba"


# ---------- The assistant ----------


def test_no_tool_takes_a_rider_id():
    for tool in RIDER_HELP_TOOLS:
        assert not {"rider", "rider_id", "user_id", "code"} & set(tool.params_json_schema["properties"]), tool.name


def test_a_rider_asks_about_today(client, db, ready, rider):
    d = delivered(db, ready, rider)
    r, model = helper(
        client,
        login(client, rider),
        "What did I earn today?",
        [call("my_earnings", period="today"), say(f"1 delivery today, ₹{d.rider_pay}.")],
    )
    assert r.json()["outcome"] == "answered" and r.json()["actions"][0]["label"] == "Added up your pay"
    assert model.requests[1].last_output()["data"]["deliveries"] == 1


def test_an_invented_amount_is_stopped(client, db, ready, rider):
    delivered(db, ready, rider)
    r, _ = helper(
        client, login(client, rider), "pay?", [call("my_earnings", period="today"), say("You earned ₹999 today.")]
    )
    assert r.json()["outcome"] == "output_blocked"


def test_only_riders_may_use_it(client, customer, admin):
    for user in (customer, admin):
        assert ask(client, login(client, user), "hi", assistant="rider_help").status_code == 403


def test_a_rider_sees_only_rider_help(client, rider):
    status = client.get("/api/v1/ai/status", headers=login(client, rider)).json()
    assert [a["id"] for a in status["assistants"]] == ["rider_help"]
    assert ask(client, login(client, rider), "hi", assistant="general").status_code == 403
