"""A payment that lands after the order's hold on the stock ran out: keep the
order if everything can be reserved again, otherwise return the money."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from app.core.exceptions import Conflict
from app.database.session import SessionLocal
from app.modules.coupons.model import Coupon, CouponFunder, CouponKind, CouponRedemption, RedemptionStatus
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import place_order, run_timeouts
from app.modules.payments.model import Payment, PaymentStatus
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.restaurants.model import Restaurant
from tests.conftest import set_dispatch
from tests.helpers import order_payload
from tests.test_delivery import booked

OK = SimulatedOutcome.success


def sql(db, statement, **params):
    db.execute(text(statement), params)
    db.commit()


def expire(db, order, seconds=1, run_job=True):
    sql(db, f"UPDATE orders SET pay_by = now() - interval '{seconds} seconds' WHERE id = :id", id=order.id)
    if run_job:
        assert run_timeouts(db).payment_expired == 1
    db.expire_all()


def test_the_stock_is_reserved_again_and_the_order_goes_ahead(db, restaurant, customer, make_item):
    item = make_item(stock=3)
    order = place_order(db, order_payload(restaurant, (item, 2)), customer)
    expire(db, order)
    assert order.status is S.PAYMENT_FAILED and item.available == 3 and booked(db, restaurant) == 0

    payment, _ = pay(db, order.id, "late-key-001", OK, customer)
    db.expire_all()
    assert payment.status is PaymentStatus.SUCCESS
    assert order.status is S.PAID and order.accept_by is not None and order.cancel_reason is None
    assert item.available == 1  # taken once, not twice
    assert booked(db, restaurant) == 1


def test_the_money_goes_back_if_the_food_is_gone(db, restaurant, customer, make_user, make_item):
    plenty, last = make_item("Dal", stock=10), make_item("Paneer", stock=1)
    order = place_order(db, order_payload(restaurant, (plenty, 2), (last, 1)), customer)
    expire(db, order)
    place_order(db, order_payload(restaurant, (last, 1)), make_user())  # someone else got the last one

    payment, _ = pay(db, order.id, "late-key-002", OK, customer)
    db.expire_all()
    assert payment.status is PaymentStatus.REFUNDED and "Paneer" in payment.failure_reason
    assert order.status is S.PAYMENT_FAILED
    assert plenty.available == 10 and last.available == 0  # nothing half-reserved
    assert booked(db, restaurant) == 1  # only the other customer's


def test_a_retry_returns_the_same_result_and_reserves_once(db, restaurant, customer, make_item):
    item = make_item(stock=5)
    order = place_order(db, order_payload(restaurant, (item, 1)), customer)
    expire(db, order)
    first, _ = pay(db, order.id, "late-key-003", OK, customer)
    again, replayed = pay(db, order.id, "late-key-003", OK, customer)
    db.expire_all()
    assert replayed and again.id == first.id and item.available == 4


def test_late_but_the_job_has_not_run_yet(db, restaurant, customer, make_item):
    item = make_item(stock=5)
    order = place_order(db, order_payload(restaurant, (item, 1)), customer)
    expire(db, order, run_job=False)
    pay(db, order.id, "late-key-004", OK, customer)
    db.expire_all()
    assert order.status is S.PAID and item.available == 4  # the hold was still there


def test_much_too_late_is_returned_even_with_stock(db, restaurant, customer, make_item):
    item = make_item(stock=5)
    order = place_order(db, order_payload(restaurant, (item, 1)), customer)
    expire(db, order, seconds=901)
    payment, _ = pay(db, order.id, "late-key-005", OK, customer)
    db.expire_all()
    assert payment.status is PaymentStatus.REFUNDED and order.status is S.PAYMENT_FAILED and item.available == 5


def test_no_delivery_slot_left_returns_the_money_and_the_stock(db, restaurant, customer, make_user, make_item):
    item = make_item(stock=5)
    order = place_order(db, order_payload(restaurant, (item, 1)), customer)
    expire(db, order)
    set_dispatch(default_kitchen_capacity=1)
    sql(db, "UPDATE restaurant_slot_capacity SET max_orders = 1")
    place_order(db, order_payload(restaurant, (item, 1)), make_user())
    payment, _ = pay(db, order.id, "late-key-006", OK, customer)
    db.expire_all()
    assert payment.status is PaymentStatus.REFUNDED and item.available == 4


def test_a_closed_restaurant_returns_the_money(db, restaurant, customer, make_item):
    order = place_order(db, order_payload(restaurant, (make_item(stock=5), 1)), customer)
    expire(db, order)
    db.get(Restaurant, restaurant.id).is_open = False
    db.commit()
    assert pay(db, order.id, "late-key-007", OK, customer)[0].status is PaymentStatus.REFUNDED


def test_a_restock_in_between_takes_units_from_the_new_cycle(db, restaurant, customer, make_item):
    item = make_item(stock=5)
    order = place_order(db, order_payload(restaurant, (item, 1)), customer)
    expire(db, order)
    sql(db, "UPDATE menu_items SET cycle_no = cycle_no + 1 WHERE id = :id", id=item.id)
    pay(db, order.id, "late-key-008", OK, customer)
    db.expire_all()
    assert order.items[0].cycle_no == item.cycle_no


@pytest.fixture
def coupon(db):
    c = Coupon(
        code="LATE50",
        description="x",
        kind=CouponKind.FLAT,
        value=50,
        max_uses_total=1,
        funded_by=CouponFunder.PLATFORM,
    )
    db.add(c)
    db.commit()
    return c


def test_the_coupon_is_used_again_or_the_money_goes_back(db, restaurant, customer, make_user, make_item, coupon):
    item = make_item(price="300.00", stock=10)
    order = place_order(db, order_payload(restaurant, (item, 1), coupon="LATE50"), customer)
    expire(db, order)
    assert coupon.times_used == 0
    pay(db, order.id, "late-key-009", OK, customer)
    db.expire_all()
    assert order.status is S.PAID and coupon.times_used == 1
    assert db.query(CouponRedemption).one().status is RedemptionStatus.APPLIED

    # Same again, but another customer has the coupon's last use by then.
    sql(db, "UPDATE coupons SET max_uses_total = 2")
    db.expire_all()
    one, two = make_user(), make_user()
    slow = place_order(db, order_payload(restaurant, (item, 1), coupon="LATE50"), one)
    expire(db, slow)
    place_order(db, order_payload(restaurant, (item, 1), coupon="LATE50"), two)
    left = item.available
    payment, _ = pay(db, slow.id, "late-key-010", OK, one)
    db.expire_all()
    assert payment.status is PaymentStatus.REFUNDED and coupon.times_used == 2 and item.available == left


def test_a_declined_late_payment_and_a_cancelled_order_take_no_money(db, restaurant, customer, make_item):
    from app.modules.orders.service import cancel

    item = make_item(stock=5)
    late = place_order(db, order_payload(restaurant, (item, 1)), customer)
    expire(db, late)
    with pytest.raises(Conflict, match="expired"):
        pay(db, late.id, "late-key-011", SimulatedOutcome.failure, customer)
    gone = place_order(db, order_payload(restaurant, (item, 1)), customer)
    cancel(db, gone.id, customer, "changed my mind")
    with pytest.raises(Conflict, match="CANCELLED"):
        pay(db, gone.id, "late-key-012", OK, customer)
    assert db.query(Payment).count() == 0


def test_two_late_payments_race_for_the_last_portion(db, restaurant, make_user, make_item):
    item = make_item(stock=1)
    people = [make_user(), make_user()]
    ids = []
    for who in people:
        o = place_order(db, order_payload(restaurant, (item, 1)), who)
        expire(db, o)
        ids.append((o.id, who.id))
    barrier = threading.Barrier(2)

    def late(pair):
        order_id, who = pair
        with SessionLocal() as s:
            from app.modules.users.model import User

            user = s.get(User, who)
            barrier.wait()
            return pay(s, order_id, f"race-{order_id}", OK, user)[0].status

    with ThreadPoolExecutor(2) as pool:
        got = sorted(st.value for st in pool.map(late, ids))
    db.expire_all()
    assert got == ["REFUNDED", "SUCCESS"] and item.available == 0
    assert sorted(db.get(Order, i).status.value for i, _ in ids) == ["PAID", "PAYMENT_FAILED"]
