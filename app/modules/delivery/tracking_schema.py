"""Shapes for live rider tracking and alerts (Rider Management, phase 3)."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.delivery.model import AlertKind, LocationSource, ReportStatus
from app.modules.orders.model import OrderStatus
from app.modules.orders.schema import GeoPoint


class LocationIn(GeoPoint):
    """What the rider app reports. `source` says whether this is the phone's GPS
    or an area the rider picked by hand; an app that doesn't say is treated as a
    hand-picked area, so it can never set off a movement alert."""

    accuracy_m: int | None = Field(default=None, ge=0, le=100_000, description="The phone's own accuracy estimate")
    source: Literal["GPS", "MANUAL"] = "MANUAL"


class TrackPoint(BaseModel):
    lat: float
    lng: float
    at: datetime
    source: LocationSource
    accuracy_m: int | None


class StopOut(BaseModel):
    order_id: uuid.UUID
    sequence: int
    drop: GeoPoint
    status: OrderStatus
    planned_at: datetime | None  # when the dispatcher planned to reach this door


class TripOut(BaseModel):
    batch_id: uuid.UUID
    restaurant: str
    pickup: GeoPoint
    picked_up: bool
    deliver_by: datetime  # the promise to the customers
    eta_at: datetime | None  # an estimate from the rider's last location: no live traffic
    running_late: bool
    stops: list[StopOut]


class TrackedRider(BaseModel):
    user_id: uuid.UUID
    name: str
    rider_code: str | None
    is_demo_fleet: bool  # simulated riders on the demo site; their points say SIMULATED
    is_online: bool
    location: GeoPoint | None
    location_source: LocationSource | None  # None: an older heartbeat with no point kept
    accuracy_m: int | None
    last_update: datetime | None
    seconds_since_update: int | None
    tracking_lost: bool  # on a delivery and nothing heard for 5 minutes
    trip: TripOut | None
    open_alerts: int


class AlertEventOut(BaseModel):
    from_status: ReportStatus | None
    to_status: ReportStatus
    note: str
    by: str  # an admin's name, or "System" when the detector opened it
    created_at: datetime


class AlertOut(BaseModel):
    id: uuid.UUID
    rider_id: uuid.UUID
    rider_name: str
    rider_code: str
    batch_id: uuid.UUID | None
    order_id: uuid.UUID | None
    kind: AlertKind
    status: ReportStatus
    summary: str
    metric: Decimal | None  # minutes or km, depending on the kind
    location: GeoPoint | None  # where it was noticed
    still_happening: bool
    first_seen_at: datetime
    last_seen_at: datetime
    events: list[AlertEventOut]


class TrackDetail(TrackedRider):
    planned_route: list[GeoPoint]  # restaurant, then each door in order (straight lines)
    actual_route: list[TrackPoint]  # this trip's points, or the last hour's
    alerts: list[AlertOut]


class AlertPage(BaseModel):
    items: list[AlertOut]
    total: int
    page: int
    page_size: int
    open: int  # OPEN + INVESTIGATING across everything, for the sidebar badge


class AlertUpdateIn(BaseModel):
    status: ReportStatus
    note: str = Field(min_length=5, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class MyLocations(BaseModel):
    """A rider's own recorded points: exactly what QuickServe kept."""

    sharing: bool  # online or delivering: the app is sending your location now
    retention_days: int
    points: list[TrackPoint]
