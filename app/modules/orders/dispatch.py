"""Rider helpers shared by the orders and delivery modules: business days,
rider pay, and an order as its rider sees it.

Phase 14 had riders PULL orders from a pool (claim/release). Phase 18
replaced that with PUSH offers of batches: see app/modules/delivery/dispatcher.py.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.orders.model import Order, OrderStatus
from app.modules.orders.schema import RiderOrder
from app.modules.outbox import service as outbox
from app.modules.restaurants.model import Restaurant
from app.modules.stores import access as store_access
from app.modules.users.model import User

# Orders a rider is collecting or carrying.
ACTIVE = (OrderStatus.ACCEPTED, OrderStatus.PREPARING, OrderStatus.READY, OrderStatus.OUT_FOR_DELIVERY)


def business_day(day: date, settings: Settings) -> tuple[datetime, datetime]:
    """[start, end) of one calendar day in the business's time zone, as aware datetimes.

    "Today" for a Chandigarh restaurant starts at midnight IST, which is 18:30
    UTC the day before. Grouping by the UTC date would put a 1 a.m. order on
    the previous day's report.
    """
    tz = ZoneInfo(settings.pricing_timezone)
    start = datetime.combine(day, time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def today(now: datetime, settings: Settings) -> date:
    return now.astimezone(ZoneInfo(settings.pricing_timezone)).date()


def rider_pay_for(distance_km: Decimal | None, settings: Settings) -> Decimal:
    raw = settings.rider_base_pay + settings.rider_pay_per_km * (distance_km or Decimal("0"))
    return raw.quantize(Decimal("1"))


def publish_assigned(db: Session, order: Order, rider: User) -> None:
    restaurant = db.get(Restaurant, order.restaurant_id)
    outbox.record(
        db,
        "order.rider_assigned",
        "order",
        order.id,
        {
            "order_id": str(order.id),
            "customer_id": str(order.customer_id),
            "restaurant_id": str(order.restaurant_id),
            "restaurant_name": restaurant.name,
            # Everyone who manages the store (primary first) is told about its orders.
            "manager_ids": [str(m) for m in store_access.manager_ids(db, restaurant.id)],
            "status": order.status.value,
            "rider_name": rider.name,
            "grand_total": str(order.grand_total),
        },
    )


def rider_order(db: Session, order: Order, restaurant: Restaurant | None = None) -> RiderOrder:
    """restaurant: pass it when you already have it (a list of orders loads them all at once)."""
    restaurant = restaurant or db.get(Restaurant, order.restaurant_id)
    return RiderOrder(
        id=order.id,
        status=order.status,
        restaurant_name=restaurant.name,
        restaurant_address=restaurant.address,
        restaurant_latitude=restaurant.latitude,
        restaurant_longitude=restaurant.longitude,
        delivery_address=order.delivery_address,
        delivery_latitude=order.delivery_latitude,
        delivery_longitude=order.delivery_longitude,
        distance_km=order.distance_km,
        item_count=sum(line.quantity for line in order.items),
        rider_pay=order.rider_pay,
        assigned_at=order.rider_assigned_at,
        created_at=order.created_at,
    )
