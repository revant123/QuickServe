import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.delivery.model import RiderAccountStatus, Vehicle
from app.modules.orders.schema import GeoPoint, RiderOrder

# ---------- Customers: AVAILABLE or NOT AVAILABLE, nothing else ----------


class DeliverySlotOut(BaseModel):
    """One delivery window as a customer sees it. Deliberately no counts, no
    reasons: never how many riders, how much kitchen room, or why it's full."""

    start: datetime
    end: datetime
    label: str = Field(examples=["7:00 PM - 7:30 PM"])
    available: bool
    # The first slot: "as soon as possible". Send delivery_slot_start = null for it.
    asap: bool


# ---------- Riders ----------


class RiderStatusIn(BaseModel):
    online: bool
    # Where the rider is. Needed to go online (once; it's kept for next time):
    # offers and the "orders near you" board are worked out from it.
    location: GeoPoint | None = None


class RiderOffer(BaseModel):
    """A batch offered to this rider. Pickup details and pay, but no customer
    addresses until they accept (the same privacy rule as Phase 14's pool)."""

    assignment_id: uuid.UUID
    expires_at: datetime
    restaurant_name: str
    restaurant_address: str
    order_count: int
    item_count: int
    total_distance_km: Decimal
    rider_pay: Decimal
    deliver_by: datetime


class RiderStop(RiderOrder):
    sequence: int  # 1 = first door
    deliver_by: datetime | None


class RiderDay(BaseModel):
    online: bool
    # Only ACTIVE riders can go online; the app explains the others.
    account_status: RiderAccountStatus
    # The rider's own average rating (null until enough customers have rated) and
    # how many ratings. Riders see their own numbers only, never who rated them.
    rating: Decimal | None
    rating_count: int
    vehicle: Vehicle
    max_orders: int
    # The rider's last known position (null until they've chosen one) and how
    # far from it the board looks for restaurants.
    location: GeoPoint | None
    pickup_radius_km: Decimal
    offer: RiderOffer | None
    # The accepted batch, in drop order (empty when free).
    active: list[RiderStop]
    delivered_today: list[RiderOrder]
    deliveries_today: int
    earnings_today: Decimal


class NearbyBatch(BaseModel):
    """A batch waiting for a rider, as the board shows it. Already batched:
    its orders, stop order and deadline are fixed. No customer addresses."""

    batch_id: uuid.UUID
    order_count: int
    item_count: int
    total_distance_km: Decimal  # restaurant to the customers, the sum of each order's distance
    rider_pay: Decimal
    deliver_by: datetime
    # False: more orders than this rider's bag takes (shown, but they can't take it).
    fits_your_bag: bool
    # It's also been offered to this rider: the offer card and the board point at the same trip.
    offered_to_you: bool


class NearbyWaiting(BaseModel):
    """READY orders at a restaurant that the dispatcher hasn't grouped into a
    trip yet (they're waiting, up to the batching window, for a partner).
    Taking them batches them on the spot, then hands the trip over."""

    order_count: int
    item_count: int
    total_distance_km: Decimal
    rider_pay: Decimal  # if every one of them fits one trip
    ready_since: datetime  # when the first was packed


class NearbyRestaurant(BaseModel):
    restaurant_id: uuid.UUID
    name: str
    address: str
    latitude: Decimal | None
    longitude: Decimal | None
    distance_km: Decimal  # from the rider, estimated by road
    batches: list[NearbyBatch]  # finished trips
    waiting: NearbyWaiting | None  # packed orders not grouped yet (null: none)


class NearbyBoard(BaseModel):
    online: bool
    location: GeoPoint | None  # null: the rider hasn't said where they are yet
    radius_km: Decimal
    # Nearest restaurant first; within one, the most urgent trip first.
    restaurants: list[NearbyRestaurant]
    # Packed orders that are OUTSIDE the radius: how many, and the nearest one's
    # distance. So an empty board can say "3 ready orders 7.2 km away" instead
    # of looking broken.
    outside_range: int
    nearest_outside_km: Decimal | None


class RejectIn(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


# ---------- Admins (internal numbers live only here) ----------


class DispatchConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    slot_minutes: int
    service_start_minute: int
    service_end_minute: int
    booking_horizon_minutes: int
    enforce_rider_capacity: bool
    rider_speed_kmph: Decimal
    handover_minutes: int
    rider_stale_minutes: int
    assumed_rider_distance_km: Decimal
    offer_timeout_seconds: int
    rider_pickup_radius_km: Decimal
    max_batch_orders: int
    batch_radius_km: Decimal
    max_extra_minutes: int
    max_route_minutes: int
    batching_window_seconds: int
    default_kitchen_capacity: int
    updated_at: datetime


class DispatchConfigIn(BaseModel):
    """Send only what changes. Ranges mirror the database CHECKs."""

    slot_minutes: int | None = Field(default=None, description="15, 20, 30 or 60")
    service_start_minute: int | None = Field(default=None, ge=0, le=1439)
    service_end_minute: int | None = Field(default=None, ge=1, le=1440)
    booking_horizon_minutes: int | None = Field(default=None, ge=30, le=1440)
    enforce_rider_capacity: bool | None = None
    rider_speed_kmph: Decimal | None = Field(default=None, gt=0, le=80)
    handover_minutes: int | None = Field(default=None, ge=0, le=30)
    rider_stale_minutes: int | None = Field(default=None, ge=1, le=240)
    assumed_rider_distance_km: Decimal | None = Field(default=None, ge=0, le=20)
    offer_timeout_seconds: int | None = Field(default=None, ge=10, le=600)
    rider_pickup_radius_km: Decimal | None = Field(default=None, gt=0, le=30)
    max_batch_orders: int | None = Field(default=None, ge=1, le=4)
    batch_radius_km: Decimal | None = Field(default=None, ge=0, le=20)
    max_extra_minutes: int | None = Field(default=None, ge=0, le=60)
    max_route_minutes: int | None = Field(default=None, ge=5, le=180)
    batching_window_seconds: int | None = Field(default=None, ge=0, le=600)
    default_kitchen_capacity: int | None = Field(default=None, ge=0, le=500)


class KitchenCapacityIn(BaseModel):
    # null = use the platform default.
    per_slot: int | None = Field(ge=0, le=500)


class SlotCapacityIn(BaseModel):
    max_orders: int | None = Field(default=None, ge=0, le=500)
    is_closed: bool | None = None


class SlotCapacityOut(BaseModel):
    """Internal view of one kitchen slot (admins only)."""

    slot_start: datetime
    slot_end: datetime
    label: str
    max_orders: int
    booked_orders: int
    is_closed: bool
    is_override: bool


class RiderProfileIn(BaseModel):
    vehicle: Vehicle | None = None
    max_orders: int | None = Field(default=None, ge=1, le=4)


class RiderProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    is_online: bool
    vehicle: Vehicle
    max_orders: int
    last_seen_at: datetime | None


class DispatchReportOut(BaseModel):
    ran: bool
    offers_expired: int
    batches_created: int
    offers_made: int
