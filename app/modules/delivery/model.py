"""Delivery slots, riders, batches and assignments (Phase 18).

Five small tables, each with the rule the database must guarantee:

  dispatch_config          ONE row (CHECK id = 1): every tunable number, editable by an admin
  rider_profiles           one per rider: online?, where?, how many orders fit on the vehicle
  restaurant_slot_capacity one per (restaurant, slot): orders the kitchen takes in that window;
                           CHECK booked_orders <= max_orders makes overbooking impossible
  delivery_batches         1-2 READY orders from one restaurant that travel together
  delivery_batch_orders    which order is in which batch, in stop order; a partial UNIQUE
                           index lets an order be in only ONE live batch
  rider_assignments        a batch offered to / accepted by a rider; partial UNIQUE indexes:
                           one live assignment per batch AND one per rider

None of this is ever shown to customers. They see AVAILABLE or NOT AVAILABLE.
"""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, Timestamps, UUIDPrimaryKey


class DispatchConfig(Base):
    """The operations team's dials. One row; the migration inserts the defaults."""

    __tablename__ = "dispatch_config"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    # --- slots ---
    slot_minutes: Mapped[int] = mapped_column(SmallInteger, default=30, server_default=text("30"))
    # Minutes after midnight (business time zone) of the first slot's start and the last slot's end.
    # Default: all day. Each restaurant's own open/closed switch still decides
    # whether it takes orders; these bound the platform's delivery hours.
    service_start_minute: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))
    service_end_minute: Mapped[int] = mapped_column(SmallInteger, default=1440, server_default=text("1440"))
    # How far ahead customers may book: 6 hours of slots.
    booking_horizon_minutes: Mapped[int] = mapped_column(SmallInteger, default=360, server_default=text("360"))
    # --- factor 1: riders ---
    enforce_rider_capacity: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    rider_speed_kmph: Mapped[Decimal] = mapped_column(Numeric(4, 1), default=Decimal("20"), server_default=text("20"))
    handover_minutes: Mapped[int] = mapped_column(SmallInteger, default=3, server_default=text("3"))
    # A rider whose app hasn't reported for this long counts as offline.
    rider_stale_minutes: Mapped[int] = mapped_column(SmallInteger, default=20, server_default=text("20"))
    # Where an online rider with no known location is assumed to be: this far from any restaurant.
    assumed_rider_distance_km: Mapped[Decimal] = mapped_column(
        Numeric(4, 2), default=Decimal("2"), server_default=text("2")
    )
    offer_timeout_seconds: Mapped[int] = mapped_column(SmallInteger, default=45, server_default=text("45"))
    # The "orders near you" board: a rider sees (and can take) batches from
    # restaurants within this road distance of where they said they are.
    rider_pickup_radius_km: Mapped[Decimal] = mapped_column(
        Numeric(4, 2), default=Decimal("5"), server_default=text("5")
    )
    # --- factor 2: batching ---
    max_batch_orders: Mapped[int] = mapped_column(SmallInteger, default=2, server_default=text("2"))
    batch_radius_km: Mapped[Decimal] = mapped_column(Numeric(4, 2), default=Decimal("1.5"), server_default=text("1.5"))
    max_extra_minutes: Mapped[int] = mapped_column(SmallInteger, default=8, server_default=text("8"))
    max_route_minutes: Mapped[int] = mapped_column(SmallInteger, default=45, server_default=text("45"))
    batching_window_seconds: Mapped[int] = mapped_column(SmallInteger, default=75, server_default=text("75"))
    # --- factor 3: kitchens ---
    default_kitchen_capacity: Mapped[int] = mapped_column(SmallInteger, default=10, server_default=text("10"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("slot_minutes IN (15, 20, 30, 60)", name="slot_minutes_allowed"),
        CheckConstraint(
            "0 <= service_start_minute AND service_start_minute < service_end_minute AND service_end_minute <= 1440",
            name="service_hours_sane",
        ),
        CheckConstraint("max_batch_orders BETWEEN 1 AND 4", name="batch_size_sane"),
        CheckConstraint("default_kitchen_capacity >= 0", name="kitchen_capacity_non_negative"),
        CheckConstraint("rider_speed_kmph > 0", name="speed_positive"),
        CheckConstraint("rider_pickup_radius_km > 0", name="pickup_radius_positive"),
    )


class Vehicle(str, enum.Enum):
    BICYCLE = "BICYCLE"
    BIKE = "BIKE"  # motorcycle / scooter


class RiderAccountStatus(str, enum.Enum):
    """Whether a rider may work. Only ACTIVE riders go online, get offers or take trips.
    Nothing is deleted at any status: delivery history and ratings stay."""

    PENDING_VERIFICATION = "PENDING_VERIFICATION"  # onboarded, documents not yet checked
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"  # temporarily stopped by an admin, with a reason
    DEACTIVATED = "DEACTIVATED"  # no longer riding; history kept, can be reactivated


class VerificationStatus(str, enum.Enum):
    NOT_SUBMITTED = "NOT_SUBMITTED"
    PENDING = "PENDING"  # details submitted, an admin hasn't checked them yet
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"


class DocumentType(str, enum.Enum):
    DRIVING_LICENCE = "DRIVING_LICENCE"
    AADHAAR = "AADHAAR"
    PAN = "PAN"
    VOTER_ID = "VOTER_ID"
    PASSPORT = "PASSPORT"


class RiderProfile(Base):
    __tablename__ = "rider_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    # The rider ID people use (support calls, the directory): QSR-1001, QSR-1002, ...
    # From a database sequence, so two onboardings at once can't get the same one.
    rider_code: Mapped[str] = mapped_column(
        String(12), unique=True, server_default=text("'QSR-' || nextval('rider_code_seq')")
    )
    # A new profile (self sign-up, or "make rider") waits for verification; the
    # migration made riders that existed before this ACTIVE.
    account_status: Mapped[RiderAccountStatus] = mapped_column(
        Enum(RiderAccountStatus, name="rider_account_status"),
        default=RiderAccountStatus.PENDING_VERIFICATION,
        server_default=text("'PENDING_VERIFICATION'"),
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Rider ratings (phase 2): kept as running totals, changed with one atomic
    # UPDATE per review (as restaurants do), so the directory never averages on the fly.
    rating_sum: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    rating_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))

    @property
    def rating(self) -> Decimal | None:
        """The average customers gave, or None until enough have rated (one bad first trip
        shouldn't define a new rider)."""
        from app.core.config import get_settings

        if self.rating_count < get_settings().rating_min_count:
            return None
        return (Decimal(self.rating_sum) / Decimal(self.rating_count)).quantize(Decimal("0.1"))

    is_online: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    vehicle: Mapped[Vehicle] = mapped_column(Enum(Vehicle, name="rider_vehicle"), default=Vehicle.BIKE)
    # How many orders fit on this vehicle at once (the delivery bag). An admin sets it.
    max_orders: Mapped[int] = mapped_column(SmallInteger, default=2, server_default=text("2"))
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    # The rider app's last heartbeat (location or going online). Older than
    # rider_stale_minutes = offline, whatever is_online says (the app was killed).
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("max_orders BETWEEN 1 AND 4", name="max_orders_sane"),
        Index("ix_rider_profiles_online", "last_seen_at", postgresql_where=text("is_online")),
    )


class RestaurantSlotCapacity(UUIDPrimaryKey, Timestamps, Base):
    """How many orders one kitchen takes for one delivery window. Created the
    first time someone books the slot (or an admin sets it), from the
    restaurant's default; an admin can change max_orders or close the slot."""

    __tablename__ = "restaurant_slot_capacity"

    restaurant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id", ondelete="CASCADE"))
    slot_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    max_orders: Mapped[int] = mapped_column(Integer)
    booked_orders: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # True once an admin set max_orders for this one slot. Changing the
    # restaurant's default then leaves this slot alone.
    is_override: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))

    __table_args__ = (
        UniqueConstraint("restaurant_id", "slot_start", name="uq_restaurant_slot_capacity_restaurant_slot"),
        CheckConstraint("booked_orders >= 0", name="booked_non_negative"),
        # The guarantee: whatever the code does, a kitchen is never booked past its limit.
        CheckConstraint("booked_orders <= max_orders", name="never_overbooked"),
    )


class BatchStatus(str, enum.Enum):
    PENDING = "PENDING"  # finalized, waiting for a rider to accept
    ASSIGNED = "ASSIGNED"  # a rider accepted it
    COMPLETED = "COMPLETED"  # every order delivered
    CANCELLED = "CANCELLED"


class DeliveryBatch(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "delivery_batches"

    restaurant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id"), index=True)
    status: Mapped[BatchStatus] = mapped_column(Enum(BatchStatus, name="batch_status"), default=BatchStatus.PENDING)
    # The plan the batch was built with (minutes from pickup), for ops dashboards.
    route_minutes: Mapped[Decimal] = mapped_column(Numeric(6, 1))
    extra_minutes: Mapped[Decimal] = mapped_column(Numeric(6, 1), default=Decimal("0"))
    # The earliest promise in the batch: offers go out by this, most urgent first.
    deliver_by: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_delivery_batches_pending", "deliver_by", postgresql_where=text("status = 'PENDING'")),)


class DeliveryBatchOrder(UUIDPrimaryKey, Base):
    __tablename__ = "delivery_batch_orders"

    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("delivery_batches.id", ondelete="CASCADE"))
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    sequence: Mapped[int] = mapped_column(SmallInteger)  # 1 = first drop
    eta_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # planned arrival at the door
    # Set if the order leaves the batch (the batch is cancelled). NULL = live membership.
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("batch_id", "sequence", name="uq_delivery_batch_orders_batch_sequence"),
        # One order, one live batch: two dispatchers can't both put it in a batch.
        Index(
            "uq_delivery_batch_orders_one_live_batch",
            "order_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
    )


class AssignmentStatus(str, enum.Enum):
    OFFERED = "OFFERED"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"  # no answer within offer_timeout_seconds
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"  # the rider gave it back before pickup


LIVE_ASSIGNMENT = "status IN ('OFFERED', 'ACCEPTED')"


class RiderAssignment(UUIDPrimaryKey, Base):
    __tablename__ = "rider_assignments"

    rider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("delivery_batches.id", ondelete="CASCADE"))
    status: Mapped[AssignmentStatus] = mapped_column(
        Enum(AssignmentStatus, name="assignment_status"), default=AssignmentStatus.OFFERED
    )
    offered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(String(200))

    __table_args__ = (
        # One live assignment per batch: a batch is never with two riders.
        Index(
            "uq_rider_assignments_one_live_per_batch", "batch_id", unique=True, postgresql_where=text(LIVE_ASSIGNMENT)
        ),
        # One live assignment per rider: a rider gets the next batch after this one.
        Index(
            "uq_rider_assignments_one_live_per_rider", "rider_id", unique=True, postgresql_where=text(LIVE_ASSIGNMENT)
        ),
        Index("ix_rider_assignments_batch", "batch_id"),
    )


class RiderVerification(Base):
    """What an admin checked before letting someone ride. One row per rider.

    Privacy: only the document TYPE and its LAST 4 characters are kept, never
    the full licence or ID number; enough to match the document when it's
    shown again, useless to anyone who reads the table. Document images need
    file storage (S3, R2, ...), which QuickServe doesn't have yet."""

    __tablename__ = "rider_verifications"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[VerificationStatus] = mapped_column(
        Enum(VerificationStatus, name="rider_verification_status"),
        default=VerificationStatus.NOT_SUBMITTED,
        server_default=text("'NOT_SUBMITTED'"),
    )
    document_type: Mapped[DocumentType | None] = mapped_column(Enum(DocumentType, name="rider_document_type"))
    document_last4: Mapped[str | None] = mapped_column(String(4))
    vehicle_number: Mapped[str | None] = mapped_column(String(15))  # registration plate, e.g. CH01AB1234
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    rejection_reason: Mapped[str | None] = mapped_column(String(300))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("document_last4 ~ '^[0-9A-Z]{4}$'", name="document_last4_format"),
        CheckConstraint("vehicle_number ~ '^[0-9A-Z]{4,15}$'", name="vehicle_number_format"),
    )


class RiderStatusChange(UUIDPrimaryKey, Base):
    """Append-only: every change to a rider's account status, who made it and why.
    changed_by is null for the system (e.g. the migration that activated existing riders)."""

    __tablename__ = "rider_status_changes"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[RiderAccountStatus | None] = mapped_column(
        Enum(RiderAccountStatus, name="rider_account_status", create_type=False)
    )
    to_status: Mapped[RiderAccountStatus] = mapped_column(
        Enum(RiderAccountStatus, name="rider_account_status", create_type=False)
    )
    reason: Mapped[str] = mapped_column(String(300))
    changed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProblemCategory(str, enum.Enum):
    """What a customer can report about a delivery, alongside their rating."""

    LATE = "LATE"
    RUDE_OR_UNSAFE = "RUDE_OR_UNSAFE"  # behaviour or riding
    FOOD_DAMAGED = "FOOD_DAMAGED"  # spilled, crushed, opened
    WRONG_ORDER = "WRONG_ORDER"
    NOT_DELIVERED = "NOT_DELIVERED"  # marked delivered but never arrived
    OTHER = "OTHER"


class ReportStatus(str, enum.Enum):
    OPEN = "OPEN"  # reported, nobody has looked yet
    INVESTIGATING = "INVESTIGATING"
    RESOLVED = "RESOLVED"  # looked into, action taken (or explained)
    DISMISSED = "DISMISSED"  # looked into, nothing wrong found


class RiderReview(UUIDPrimaryKey, Base):
    """A customer's rating of the rider who delivered their order. One per order:
    the UNIQUE on order_id makes a second rating impossible, not merely checked.

    A rating can carry a report (problem_category set). A report is an
    investigation signal for an admin, never an automatic penalty; its status
    and every note are kept (rider_report_events)."""

    __tablename__ = "rider_reviews"

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), unique=True)
    rider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    rating: Mapped[int] = mapped_column(SmallInteger)
    comment: Mapped[str] = mapped_column(String(500), default="", server_default=text("''"))
    problem_category: Mapped[ProblemCategory | None] = mapped_column(
        Enum(ProblemCategory, name="rider_problem_category")
    )
    problem_details: Mapped[str | None] = mapped_column(String(500))
    report_status: Mapped[ReportStatus | None] = mapped_column(Enum(ReportStatus, name="rider_report_status"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating_range"),
        # A report and its status come together: no status without a report, no report without one.
        CheckConstraint("(problem_category IS NULL) = (report_status IS NULL)", name="report_has_status"),
        Index("ix_rider_reviews_rider_newest", "rider_id", text("created_at DESC")),
        Index(
            "ix_rider_reviews_open_reports",
            "created_at",
            postgresql_where=text("report_status IN ('OPEN', 'INVESTIGATING')"),
        ),
    )


class RiderReportEvent(UUIDPrimaryKey, Base):
    """Append-only investigation history of a reported review: every status change
    and note, who made it, when."""

    __tablename__ = "rider_report_events"

    review_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rider_reviews.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[ReportStatus | None] = mapped_column(
        Enum(ReportStatus, name="rider_report_status", create_type=False)
    )
    to_status: Mapped[ReportStatus] = mapped_column(Enum(ReportStatus, name="rider_report_status", create_type=False))
    note: Mapped[str] = mapped_column(String(500))
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))  # null: the customer's report
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LocationSource(str, enum.Enum):
    GPS = "GPS"  # the phone's position
    MANUAL = "MANUAL"  # an area the rider picked; says where they are, not how they move
    SIMULATED = "SIMULATED"  # the demo fleet's simulator


class RiderLocationPing(Base):
    """Where a rider was, and when. Recorded ONLY while they're online or carrying
    a delivery (riders.heartbeat), at most one every LOCATION_MIN_INTERVAL seconds,
    and deleted after location_retention_days (tracking.purge_old_locations).
    The rider app says when location is being shared; there is no hidden tracking."""

    __tablename__ = "rider_location_pings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    accuracy_m: Mapped[int | None] = mapped_column(Integer)  # the phone's own estimate, in metres
    source: Mapped[LocationSource] = mapped_column(Enum(LocationSource, name="rider_location_source"))
    on_delivery: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))

    __table_args__ = (
        Index("ix_rider_location_pings_rider_time", "rider_id", text("recorded_at DESC")),
        Index("ix_rider_location_pings_recorded_at", "recorded_at"),  # the retention purge
        CheckConstraint("accuracy_m IS NULL OR accuracy_m >= 0", name="accuracy_non_negative"),
    )


class AlertKind(str, enum.Enum):
    ROUTE_DEVIATION = "ROUTE_DEVIATION"  # well away from the planned route
    LONG_STOP = "LONG_STOP"  # not moving for a long time, away from the restaurant and the doors
    GPS_LOST = "GPS_LOST"  # the app stopped reporting during a delivery
    DELAYED = "DELAYED"  # past the promised time and not delivered
    COMPLETED_FAR = "COMPLETED_FAR"  # marked delivered far from the customer's address


class RiderAlert(UUIDPrimaryKey, Base):
    """An automatic signal for an admin to look into. NEVER proof of misconduct and
    never acted on automatically: traffic, a closed road, a weak GPS fix, a
    dead phone or a customer who came down late all look like these.

    One open alert per (rider, trip, kind): re-detection updates last_seen_at
    and still_happening instead of piling up duplicates."""

    __tablename__ = "rider_alerts"

    rider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    batch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("delivery_batches.id"))
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"))
    kind: Mapped[AlertKind] = mapped_column(Enum(AlertKind, name="rider_alert_kind"))
    status: Mapped[ReportStatus] = mapped_column(
        Enum(ReportStatus, name="rider_report_status", create_type=False),
        default=ReportStatus.OPEN,
        server_default=text("'OPEN'"),
    )
    summary: Mapped[str] = mapped_column(String(300))  # plain words: "1.9 km from the planned route"
    metric: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))  # km or minutes, depending on kind
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))  # where it was noticed
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    still_happening: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_rider_alerts_rider_time", "rider_id", text("first_seen_at DESC")),
        Index(
            "uq_rider_alerts_one_open",
            "rider_id",
            text("coalesce(batch_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            text("coalesce(order_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            "kind",
            unique=True,
            postgresql_where=text("status IN ('OPEN', 'INVESTIGATING')"),
        ),
    )


class RiderAlertEvent(UUIDPrimaryKey, Base):
    """Append-only investigation history of an alert."""

    __tablename__ = "rider_alert_events"

    alert_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rider_alerts.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[ReportStatus | None] = mapped_column(
        Enum(ReportStatus, name="rider_report_status", create_type=False)
    )
    to_status: Mapped[ReportStatus] = mapped_column(Enum(ReportStatus, name="rider_report_status", create_type=False))
    note: Mapped[str] = mapped_column(String(500))
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))  # null: the detector
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
