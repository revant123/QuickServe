"""Live tracking and alerts: admins only. A rider sees only their own points;
customers never see a rider's location history."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth.dependencies import require_roles
from app.modules.delivery import tracking
from app.modules.delivery.model import AlertKind, ReportStatus
from app.modules.delivery.tracking_schema import (
    AlertOut,
    AlertPage,
    AlertUpdateIn,
    MyLocations,
    TrackDetail,
    TrackedRider,
)
from app.modules.users.model import Role, User

router = APIRouter(tags=["admin: rider tracking"])


@router.get("/admin/tracking/riders", response_model=list[TrackedRider])
def live_riders(db: Session = Depends(get_db), _: User = Depends(require_roles(Role.ADMIN))):
    """Admins. Riders on a shift or a delivery: last location, its age and
    accuracy, the current trip with an estimated arrival, and open alerts."""
    return tracking.active_riders(db)


@router.get("/admin/tracking/riders/{rider_id}", response_model=TrackDetail)
def rider_track(rider_id: uuid.UUID, db: Session = Depends(get_db), _: User = Depends(require_roles(Role.ADMIN))):
    """Admins. One rider: planned route vs the route actually taken on this
    trip (or the last hour), and their recent alerts."""
    return tracking.rider_track(db, rider_id)


@router.get("/admin/rider-alerts", response_model=AlertPage)
def alerts(
    status: list[ReportStatus] | None = Query(default=None, description="Default: OPEN and INVESTIGATING"),
    kind: AlertKind | None = None,
    rider_id: uuid.UUID | None = None,
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(Role.ADMIN)),
):
    """Admins. Signals for a person to look into: route deviation, long stops,
    lost location, delays, delivered far from the door. Newest first."""
    return tracking.alert_page(db, status, kind, rider_id, page, page_size)


@router.patch("/admin/rider-alerts/{alert_id}", response_model=AlertOut)
def update_alert(
    alert_id: uuid.UUID,
    body: AlertUpdateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(Role.ADMIN)),
):
    """Admins. Investigate, resolve, dismiss or reopen, always with a note.
    Never changes the rider's account by itself."""
    return tracking.update_alert(db, alert_id, body.status, body.note, admin)


@router.get("/rider/my-locations", response_model=MyLocations, tags=["riders"])
def my_locations(
    hours: int = Query(default=24, ge=1, le=24 * 30),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.RIDER)),
):
    """Riders. Your own recorded locations: what was kept, and for how long."""
    return tracking.my_locations(db, user, hours)
