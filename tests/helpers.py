from app.modules.delivery import dispatcher, riders
from app.modules.delivery.schema import RiderStatusIn
from app.modules.orders.model import Order
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.schema import GeoPoint, OrderCreate, OrderLineIn
from app.modules.orders.service import change_status

# About 1 km by road from the test restaurant in Sector 17 (see conftest.py).
NEAR = GeoPoint(lat=30.7333, lng=76.7794)


def order_payload(restaurant, *lines, location: GeoPoint = NEAR, coupon: str | None = None, expected_total=None):
    """lines: (menu_item, quantity) pairs. The customer comes from the logged-in user, not the payload."""
    return OrderCreate(
        restaurant_id=restaurant.id,
        delivery_address="House 12, Sector 22, Chandigarh",
        delivery_location=location,
        items=[OrderLineIn(menu_item_id=item.id, quantity=qty) for item, qty in lines],
        coupon_code=coupon,
        expected_total=expected_total,
    )


# Next to the test restaurant in Sector 17: where a rider waits for orders.
AT_RESTAURANT = GeoPoint(lat=30.7398, lng=76.7827)


def go_online(db, rider, location: GeoPoint = AT_RESTAURANT):
    return riders.set_status(db, rider, RiderStatusIn(online=True, location=location))


def give_to(db, order_id, rider):
    """Phase 18: a READY order reaches this rider the real way. The rider goes
    online, the dispatcher batches the order and offers the batch, the rider accepts."""
    if db.get(Order, order_id, populate_existing=True).rider_id == rider.id:
        return  # already theirs (it was batched with an earlier order)
    go_online(db, rider)
    dispatcher.run(db)
    offer = riders.my_day(db, rider).offer
    assert offer is not None, "the dispatcher offered this rider nothing"
    dispatcher.accept(db, offer.assignment_id, rider)
    assert db.get(Order, order_id, populate_existing=True).rider_id == rider.id


def rider_steps(db, order_id, rider, until=S.DELIVERED):
    """The order (READY) goes to the rider, who picks it up and delivers it with the customer's code."""
    give_to(db, order_id, rider)
    change_status(db, order_id, S.OUT_FOR_DELIVERY, rider)
    if until is S.DELIVERED:
        code = db.get(Order, order_id, populate_existing=True).delivery_code
        change_status(db, order_id, S.DELIVERED, rider, delivery_code=code)
