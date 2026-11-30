"""The demo site's simulated riders (app/modules/delivery/demo_fleet.py, scripts/seed.py)."""

from sqlalchemy import select, text

from app.modules.delivery import availability, demo_fleet, riders
from app.modules.delivery.model import AssignmentStatus, BatchStatus, DeliveryBatch, RiderAssignment, RiderProfile
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import change_status, place_order
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.pricing.geo import straight_line_km
from app.modules.users.model import Role, User
from scripts.seed import FLEET_PER_RESTAURANT, add_demo_fleet
from tests.conftest import set_dispatch
from tests.helpers import order_payload


def fleet(db):
    db.expire_all()
    return db.execute(
        select(User, RiderProfile)
        .join(RiderProfile, RiderProfile.user_id == User.id)
        .where(User.email.like(f"%@{demo_fleet.FLEET_DOMAIN}"))
    ).all()


def test_every_restaurant_gets_riders_nearby_and_running_it_twice_adds_none(db, restaurant, owner):
    second = type(restaurant)(
        owner_id=owner.id, name="Pal Dhaba", address="Sector 28", latitude=30.7213, longitude=76.8048
    )
    db.add(second)
    db.commit()
    assert add_demo_fleet(db, "fleet-pass-12345") == 2 * FLEET_PER_RESTAURANT
    assert add_demo_fleet(db, "fleet-pass-12345") == 0
    rows = fleet(db)
    assert sorted(u.email for u, _ in rows) == [
        "pal-dhaba-1@fleet.quickserve.dev",
        "pal-dhaba-2@fleet.quickserve.dev",
        "sharma-dhaba-1@fleet.quickserve.dev",
        "sharma-dhaba-2@fleet.quickserve.dev",
    ]
    for user, profile in rows:
        home = restaurant if user.email.startswith("sharma") else second
        assert user.role is Role.RIDER and profile.is_online and 1 <= profile.max_orders <= 2
        assert (
            straight_line_km(
                float(home.latitude), float(home.longitude), float(profile.latitude), float(profile.longitude)
            )
            < 0.6
        )


def test_the_fleet_keeps_slots_available_and_a_real_rider_stays_as_they_were(db, restaurant, rider):
    set_dispatch(enforce_rider_capacity=True)
    add_demo_fleet(db, "fleet-pass-12345")
    riders.profile_for(db, rider)
    db.execute(text("UPDATE rider_profiles SET last_seen_at = now() - interval '1 hour'"))
    db.commit()
    availability._bump()
    assert not any(s.available for s in availability.list_slots(db, restaurant.id, 30.7333, 76.7794))
    assert demo_fleet.tick(db).online == FLEET_PER_RESTAURANT  # the heartbeat
    availability._bump()
    assert availability.list_slots(db, restaurant.id, 30.7333, 76.7794)[0].available
    db.expire_all()
    assert db.get(RiderProfile, rider.id).is_online is False  # rider@ isn't part of the fleet


def test_a_fleet_rider_takes_an_order_from_offer_to_the_door(db, restaurant, make_item, customer, owner):
    set_dispatch(enforce_rider_capacity=True, batching_window_seconds=0)
    add_demo_fleet(db, "fleet-pass-12345")
    dish = make_item("Dal Makhani", "240.00", stock=None, track_stock=False)
    order = place_order(db, order_payload(restaurant, (dish, 1)), customer)
    pay(db, order.id, "fleet-1", SimulatedOutcome.success, customer)
    for s in (S.ACCEPTED, S.PREPARING, S.READY):
        change_status(db, order.id, s, owner)
    [offer] = (
        db.execute(select(RiderAssignment).where(RiderAssignment.status == AssignmentStatus.OFFERED)).scalars().all()
    )

    def later(sql):
        db.execute(text(sql), {"id": order.id})
        db.commit()

    assert demo_fleet.tick(db).accepted == 0  # a person takes a moment to tap Accept
    later("UPDATE rider_assignments SET offered_at = offered_at - interval '36 seconds'")
    assert demo_fleet.tick(db).accepted == 1
    assert demo_fleet.tick(db).picked_up == 0  # still riding to the restaurant
    later("UPDATE orders SET rider_assigned_at = rider_assigned_at - interval '3 minutes' WHERE id = :id")
    assert demo_fleet.tick(db).picked_up == 1
    later(
        "UPDATE order_status_events SET created_at = created_at - interval '10 minutes'"
        " WHERE order_id = :id AND to_status = 'OUT_FOR_DELIVERY'"
    )
    assert demo_fleet.tick(db).delivered == 1
    db.expire_all()
    done = db.get(Order, order.id)
    assert done.status is S.DELIVERED and done.rider_id == offer.rider_id and done.rider_pay > 0
    assert db.get(DeliveryBatch, offer.batch_id).status is BatchStatus.COMPLETED
