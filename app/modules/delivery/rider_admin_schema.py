"""Shapes for the admin Rider Management API (rider_accounts.py)."""

import enum
import re
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.delivery.model import DocumentType, RiderAccountStatus, Vehicle, VerificationStatus
from app.modules.orders.model import OrderStatus


class Availability(str, enum.Enum):
    """What the directory's status column shows. Account status comes first:
    a suspended rider shows SUSPENDED even while finishing a trip (on_delivery says so)."""

    AVAILABLE = "AVAILABLE"  # active, online, recently seen, nothing in hand
    ON_DELIVERY = "ON_DELIVERY"  # active, holding a trip
    OFFLINE = "OFFLINE"  # active, not online (or the app stopped reporting)
    PENDING = "PENDING"  # waiting for verification
    SUSPENDED = "SUSPENDED"
    DEACTIVATED = "DEACTIVATED"


class DirectorySort(str, enum.Enum):
    NAME = "name"
    RIDER_ID = "rider_id"
    JOINED = "joined"
    LAST_SEEN = "last_seen"
    TOTAL = "total_deliveries"
    COMPLETED = "completed_deliveries"
    CANCELLED = "cancelled_deliveries"
    RATING = "rating"


class StatusAction(str, enum.Enum):
    ACTIVATE = "ACTIVATE"  # pending verification -> active (documents already verified)
    SUSPEND = "SUSPEND"
    REACTIVATE = "REACTIVATE"  # suspended or deactivated -> active
    DEACTIVATE = "DEACTIVATE"


class RiderRow(BaseModel):
    user_id: uuid.UUID
    rider_code: str  # QSR-1001
    name: str
    email: str
    phone: str | None
    avatar_url: str | None  # null until file storage exists; show initials
    rating_avg: Decimal | None  # null until the rider has ratings
    rating_count: int
    total_deliveries: int  # orders ever assigned to them
    completed_deliveries: int
    cancelled_deliveries: int  # assigned, then cancelled or rejected (not necessarily their fault)
    availability: Availability
    on_delivery: bool
    account_status: RiderAccountStatus
    verification_status: VerificationStatus
    vehicle: Vehicle
    is_demo_fleet: bool  # one of the simulated riders on the demo site
    last_seen_at: datetime | None
    joined_at: datetime


class RiderDirectoryPage(BaseModel):
    items: list[RiderRow]
    total: int  # matching riders, across all pages
    page: int
    page_size: int


class RiderSummary(BaseModel):
    """The statistics cards. Each rider is counted once, by availability."""

    total: int
    available: int
    on_delivery: int
    offline: int
    pending: int
    suspended: int
    deactivated: int
    awaiting_verification: int  # documents submitted, not yet checked


class VerificationOut(BaseModel):
    status: VerificationStatus
    document_type: DocumentType | None
    document_last4: str | None
    vehicle_number: str | None
    submitted_at: datetime | None
    reviewed_at: datetime | None
    reviewed_by: str | None  # the admin's name
    rejection_reason: str | None


class StatusChangeOut(BaseModel):
    from_status: RiderAccountStatus | None
    to_status: RiderAccountStatus
    reason: str
    changed_by: str  # an admin's name, or "System"
    created_at: datetime


class DeliveryRow(BaseModel):
    order_id: uuid.UUID
    restaurant: str
    status: OrderStatus
    assigned_at: datetime | None
    delivered_at: datetime | None
    distance_km: Decimal | None
    rider_pay: Decimal | None


class RiderDetail(RiderRow):
    max_orders: int
    is_online: bool
    verification: VerificationOut
    status_history: list[StatusChangeOut]  # newest first
    recent_deliveries: list[DeliveryRow]  # the last 20


def _upper_alnum(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = re.sub(r"[\s-]", "", value).upper()
    return cleaned or None


class OnboardIn(BaseModel):
    """An admin onboarding an existing customer. Only the LAST 4 characters of
    the document number are accepted: the full number is never sent or kept."""

    user_id: uuid.UUID
    phone: str = Field(min_length=8, max_length=20)
    vehicle: Vehicle
    max_orders: int = Field(default=2, ge=1, le=4)
    document_type: DocumentType
    document_last4: str = Field(description="The last 4 characters of the document number")
    vehicle_number: str | None = Field(default=None, description="Registration plate; required for a motorbike")

    @field_validator("document_last4", "vehicle_number", mode="before")
    @classmethod
    def _clean(cls, v):
        return _upper_alnum(v) if isinstance(v, str) else v

    @field_validator("document_last4")
    @classmethod
    def _last4(cls, v: str) -> str:
        if not re.fullmatch(r"[0-9A-Z]{4}", v or ""):
            raise ValueError("Enter exactly the last 4 letters or digits of the document number")
        return v

    @field_validator("vehicle_number")
    @classmethod
    def _plate(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"[0-9A-Z]{4,15}", v):
            raise ValueError("Enter the registration number, e.g. CH01AB1234")
        return v

    @model_validator(mode="after")
    def _motorbike_rules(self):
        # A motorbike needs a licence and a registration; a bicycle needs neither.
        if self.vehicle is Vehicle.BIKE:
            if self.vehicle_number is None:
                raise ValueError("A motorbike rider needs the vehicle registration number")
            if self.document_type is not DocumentType.DRIVING_LICENCE:
                raise ValueError("A motorbike rider must be verified with a driving licence")
        return self


class VerificationDecisionIn(BaseModel):
    approve: bool
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason", mode="before")
    @classmethod
    def _blank(cls, v):
        return v.strip() or None if isinstance(v, str) else v


class StatusChangeIn(BaseModel):
    action: StatusAction
    # Always required: the history has to say why.
    reason: str = Field(min_length=5, max_length=300)

    @field_validator("reason", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v
