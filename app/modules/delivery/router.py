import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth.dependencies import get_current_user, require_roles
from app.modules.delivery import admin, availability, dispatcher, nearby, presence, riders
from app.modules.delivery.config import get_config
from app.modules.delivery.schema import (
    DeliverySlotOut,
    DispatchConfigIn,
    DispatchConfigOut,
    DispatchReportOut,
    KitchenCapacityIn,
    NearbyBoard,
    RejectIn,
    RiderDay,
    RiderProfileIn,
    RiderProfileOut,
    RiderStatusIn,
    SlotCapacityIn,
    SlotCapacityOut,
)
from app.modules.delivery.tracking_schema import LocationIn
from app.modules.users.model import Role, User

router = APIRouter()


# ---------- Customers ----------


@router.get("/restaurants/{restaurant_id}/delivery-slots", response_model=list[DeliverySlotOut], tags=["delivery"])
def delivery_slots(
    restaurant_id: uuid.UUID,
    lat: float = Query(ge=-90, le=90),
    lng: float = Query(ge=-180, le=180),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Delivery windows for this restaurant and address, each AVAILABLE or not.

    The first is "as soon as possible". Availability may be a few seconds old;
    placing the order re-checks it (409 if it has just gone)."""
    return availability.list_slots(db, restaurant_id, lat, lng)


# ---------- Riders ----------


@router.get("/rider/me", response_model=RiderDay, tags=["riders"])
def rider_day(db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))):
    """Riders. Online or not, an offer waiting for an answer, the batch you're delivering, today's earnings."""
    return riders.my_day(db, user)


@router.put("/rider/status", response_model=RiderProfileOut, tags=["riders"])
def rider_status(body: RiderStatusIn, db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))):
    """Riders. Go online (offers start coming) or offline (409 while you hold a delivery)."""
    return riders.set_status(db, user, body)


@router.post("/rider/heartbeat", status_code=204, tags=["riders"])
def rider_heartbeat(user: User = Depends(require_roles(Role.RIDER))) -> None:
    """Riders. "The app is open", every 10 s while online. Kept only in Redis, for
    30 s: miss it, and offers go to the next rider until the app is back."""
    presence.beat(user.id)


@router.post("/rider/location", response_model=RiderProfileOut, tags=["riders"])
def rider_location(body: LocationIn, db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))):
    """Riders. The app's location while online (every ~30 s, 15 s on a trip), and
    how the rider moves their chosen location. Silent for 20 minutes = offline.
    `source` GPS or MANUAL and `accuracy_m` are optional; while online or
    delivering the point is also kept for live tracking (30 days)."""
    return riders.heartbeat(db, user, body)


@router.post("/rider/offers/{assignment_id}/accept", response_model=RiderDay, tags=["riders"])
def accept_offer(
    assignment_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))
):
    """Riders. Take the offered batch. 409 if the offer expired first."""
    dispatcher.accept(db, assignment_id, user)
    return riders.my_day(db, user)


@router.post("/rider/offers/{assignment_id}/reject", response_model=RiderDay, tags=["riders"])
def reject_offer(
    assignment_id: uuid.UUID,
    body: RejectIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.RIDER)),
):
    """Riders. Turn the offer down; it goes to the next rider."""
    dispatcher.reject(db, assignment_id, user, body.reason if body else None)
    return riders.my_day(db, user)


@router.get("/rider/nearby", response_model=NearbyBoard, tags=["riders"])
def nearby_board(db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))):
    """Riders. Orders near you: batches waiting at restaurants within your pickup
    radius of the location you chose, grouped by restaurant, nearest first.
    Every batch is already final (batched, stop order and deadline fixed).
    Empty until you've chosen a location and gone online. Poll every few seconds."""
    return nearby.board(db, user)


@router.post("/rider/batches/{batch_id}/take", response_model=RiderDay, tags=["riders"])
def take_batch(batch_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))):
    """Riders. Take a batch from the board. First to take it wins; 409 if another
    rider got there first, it's outside your range, or your bag is too small."""
    nearby.take(db, batch_id, user)
    return riders.my_day(db, user)


@router.post("/rider/restaurants/{restaurant_id}/take-ready", response_model=RiderDay, tags=["riders"])
def take_ready(
    restaurant_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))
):
    """Riders. Take a restaurant's packed orders that aren't grouped into a trip
    yet: they're batched now (sized to your bag), then the trip is yours. 409 if
    another rider got there first, it's outside your range, or you're busy."""
    nearby.take_ready(db, restaurant_id, user)
    return riders.my_day(db, user)


@router.post("/rider/batch/give-back", response_model=RiderDay, tags=["riders"])
def give_back(db: Session = Depends(get_db), user: User = Depends(require_roles(Role.RIDER))):
    """Riders. Hand back the batch you accepted, before pickup."""
    dispatcher.give_back(db, user)
    return riders.my_day(db, user)


# ---------- Admins: the internal numbers ----------


@router.get("/admin/dispatch-config", response_model=DispatchConfigOut, tags=["admin"])
def read_config(db: Session = Depends(get_db), _: User = Depends(require_roles(Role.ADMIN))):
    return get_config(db)


@router.patch("/admin/dispatch-config", response_model=DispatchConfigOut, tags=["admin"])
def change_config(body: DispatchConfigIn, db: Session = Depends(get_db), _: User = Depends(require_roles(Role.ADMIN))):
    """Slots, batching, riders and the default kitchen limit. Send only the fields that change."""
    return admin.update_config(db, body)


@router.put("/admin/restaurants/{restaurant_id}/kitchen-capacity", response_model=list[SlotCapacityOut], tags=["admin"])
def restaurant_capacity(
    restaurant_id: uuid.UUID,
    body: KitchenCapacityIn,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(Role.ADMIN)),
):
    """Orders per slot for this restaurant (null: the platform default). Returns the upcoming slots."""
    admin.set_restaurant_capacity(db, restaurant_id, body.per_slot)
    return admin.list_slots(db, restaurant_id)


@router.get("/admin/restaurants/{restaurant_id}/slots", response_model=list[SlotCapacityOut], tags=["admin"])
def restaurant_slots(
    restaurant_id: uuid.UUID, db: Session = Depends(get_db), _: User = Depends(require_roles(Role.ADMIN))
):
    """Internal: each upcoming slot's kitchen limit, bookings and whether it's closed."""
    return admin.list_slots(db, restaurant_id)


@router.put("/admin/restaurants/{restaurant_id}/slots/{slot_start}", response_model=SlotCapacityOut, tags=["admin"])
def restaurant_slot(
    restaurant_id: uuid.UUID,
    slot_start: datetime,
    body: SlotCapacityIn,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(Role.ADMIN)),
):
    """One slot: a different limit, or open/close it. slot_start like 2026-11-29T19:30:00+05:30."""
    return admin.set_slot(db, restaurant_id, slot_start, body)


@router.patch("/admin/riders/{rider_id}", response_model=RiderProfileOut, tags=["admin"])
def rider_profile(
    rider_id: uuid.UUID,
    body: RiderProfileIn,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(Role.ADMIN)),
):
    """Rider eligibility and capacity: vehicle and orders per trip (1-4)."""
    return admin.set_rider(db, rider_id, body)


@router.post("/admin/jobs/dispatch", response_model=DispatchReportOut, tags=["admin"])
def run_dispatch(db: Session = Depends(get_db), _: User = Depends(require_roles(Role.ADMIN))):
    """One dispatch pass by hand, without waiting for batch partners (the worker
    runs a normal pass every few seconds)."""
    return dispatcher.run(db, no_wait=True).__dict__
