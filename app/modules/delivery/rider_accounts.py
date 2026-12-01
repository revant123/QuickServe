"""Rider management for admins: onboarding, verification, account status, the
directory and the profile (Rider Management, phase 1).

Account lifecycle (RiderAccountStatus):

    customer --onboard--> PENDING_VERIFICATION --verify--> ACTIVE <--reactivate-- SUSPENDED
                                   |                          |  \\--suspend-------->/
                                   |                          |
                                   +-------deactivate-------->+--deactivate--> DEACTIVATED --reactivate--> ACTIVE

Only ACTIVE riders go online, get offers or take trips (riders.set_status,
dispatcher.free_riders, nearby._can_take_here, the demo fleet). Every change
writes a rider_status_changes row with who and why, in the same transaction.
Nothing is ever deleted: deactivation stops new work; orders, deliveries and
history stay.

Single role per account: users.role is one value and every permission check
reads it, so a customer who becomes a rider keeps the SAME account (no
duplicate), but can't order food with it while they're a rider. Proper
multiple roles would touch every permission check; it's a separate project.
"""

import logging
import re
import uuid
from datetime import timedelta

from sqlalchemy import Numeric, Select, and_, case, cast, exists, func, literal, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import Conflict, NotFound, Unprocessable
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.delivery.config import get_config
from app.modules.delivery.fleet_ids import FLEET_DOMAIN
from app.modules.delivery.model import (
    AssignmentStatus,
    RiderAccountStatus,
    RiderAssignment,
    RiderProfile,
    RiderStatusChange,
    RiderVerification,
    VerificationStatus,
)
from app.modules.delivery.rider_admin_schema import (
    Availability,
    DeliveryRow,
    DirectorySort,
    OnboardIn,
    RiderDetail,
    RiderDirectoryPage,
    RiderRow,
    RiderSummary,
    StatusAction,
    StatusChangeOut,
    VerificationOut,
)
from app.modules.delivery.riders import profile_for
from app.modules.menu import repository as menu_repo
from app.modules.orders.dispatch import ACTIVE
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, RoleChange, User

log = logging.getLogger("quickserve.riders")

S = RiderAccountStatus
IN_PROGRESS = (OrderStatus.PLACED, OrderStatus.PAID, *ACTIVE)  # a customer's unfinished order
FAILED = (OrderStatus.CANCELLED, OrderStatus.REJECTED)


# ---------- phone numbers ----------


def normalize_phone(raw: str) -> str:
    """'98765 43210', '+91-98765-43210', '09876543210' -> '+919876543210'.
    A 10-digit number is taken as Indian (+91); anything else must start with +."""
    text = raw.strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("+"):
        if not 8 <= len(digits) <= 15:
            raise Unprocessable("Enter a phone number with its country code, e.g. +91 98765 43210")
        return "+" + digits
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    raise Unprocessable("Enter a 10-digit mobile number, or one starting with + and the country code")


# ---------- the lifecycle ----------


def _record(db: Session, profile: RiderProfile, to: RiderAccountStatus, reason: str, admin: User | None) -> None:
    db.add(
        RiderStatusChange(
            user_id=profile.user_id,
            from_status=profile.account_status,
            to_status=to,
            reason=reason,
            changed_by=admin.id if admin else None,
        )
    )
    profile.account_status = to


def _carrying(db: Session, user_id: uuid.UUID) -> bool:
    return db.execute(
        select(
            exists().where(RiderAssignment.rider_id == user_id, RiderAssignment.status == AssignmentStatus.ACCEPTED)
            | exists().where(Order.rider_id == user_id, Order.status.in_(ACTIVE))
        )
    ).scalar_one()


def _locked_rider(db: Session, user_id: uuid.UUID) -> tuple[User, RiderProfile]:
    user = db.execute(select(User).where(User.id == user_id).with_for_update()).scalar_one_or_none()
    if user is None or user.role is not Role.RIDER:
        raise NotFound("Rider not found")
    return user, profile_for(db, user, lock=True)


def _verification(db: Session, user_id: uuid.UUID) -> RiderVerification:
    v = db.get(RiderVerification, user_id)
    if v is None:
        v = RiderVerification(user_id=user_id, status=VerificationStatus.NOT_SUBMITTED)
        db.add(v)
        db.flush()
    return v


def onboard(db: Session, body: OnboardIn, admin: User) -> RiderDetail:
    """Turn an existing customer into a rider who is waiting for verification.
    Same account, no duplicate; their order history stays theirs."""
    phone = normalize_phone(body.phone)
    with transaction(db):
        now = menu_repo.db_now(db)
        user = db.execute(select(User).where(User.id == body.user_id).with_for_update()).scalar_one_or_none()
        if user is None:
            raise NotFound("Account not found")
        if user.role is not Role.CUSTOMER:
            raise Conflict("Only a customer account can be onboarded as a rider")
        if db.execute(select(exists().where(Order.customer_id == user.id, Order.status.in_(IN_PROGRESS)))).scalar_one():
            raise Conflict(f"{user.name} has an order in progress. Try again once it's delivered or cancelled")
        taken = db.execute(select(User.id).where(User.phone == phone, User.id != user.id)).first()
        if taken:
            raise Conflict("That phone number belongs to another account")

        user.phone = phone
        user.role = Role.RIDER
        db.add(RoleChange(user_id=user.id, changed_by=admin.id, from_role=Role.CUSTOMER, to_role=Role.RIDER))
        profile = profile_for(db, user, lock=True)
        profile.vehicle, profile.max_orders, profile.is_online = body.vehicle, body.max_orders, False
        if profile.account_status is not S.PENDING_VERIFICATION:
            # A former rider coming back: checked again before they ride again.
            _record(db, profile, S.PENDING_VERIFICATION, "Onboarded again; documents to be checked", admin)
        else:
            db.add(
                RiderStatusChange(
                    user_id=user.id,
                    from_status=None,
                    to_status=S.PENDING_VERIFICATION,
                    reason="Onboarded by an admin; documents to be checked",
                    changed_by=admin.id,
                )
            )
        v = _verification(db, user.id)
        v.status = VerificationStatus.PENDING
        v.document_type, v.document_last4 = body.document_type, body.document_last4
        v.vehicle_number = body.vehicle_number
        v.submitted_at, v.reviewed_at, v.reviewed_by, v.rejection_reason = now, None, None, None
        try:
            db.flush()
        except IntegrityError as exc:  # two onboardings racing for one phone number
            raise Conflict("That phone number belongs to another account") from exc
    log_event(log, logging.INFO, "rider onboarded", user_id=user.id, by=admin.id)
    return detail(db, user.id)


def review_verification(db: Session, user_id: uuid.UUID, approve: bool, reason: str | None, admin: User) -> RiderDetail:
    """Approve: verified, and a rider waiting for verification becomes ACTIVE.
    Reject: needs a reason; they stay PENDING_VERIFICATION until resubmitted."""
    if user_id == admin.id:
        raise Conflict("You can't verify your own account")
    with transaction(db):
        now = menu_repo.db_now(db)
        _, profile = _locked_rider(db, user_id)
        v = _verification(db, user_id)
        if v.status is not VerificationStatus.PENDING:
            raise Conflict("There's nothing waiting to be verified for this rider")
        v.reviewed_at, v.reviewed_by = now, admin.id
        if approve:
            v.status, v.rejection_reason = VerificationStatus.VERIFIED, None
            if profile.account_status is S.PENDING_VERIFICATION:
                _record(db, profile, S.ACTIVE, reason or "Documents verified", admin)
        else:
            if not reason:
                raise Unprocessable("Say why the documents were rejected, so the rider can fix it")
            v.status, v.rejection_reason = VerificationStatus.REJECTED, reason
    log_event(log, logging.INFO, "rider verification reviewed", user_id=user_id, by=admin.id, approved=approve)
    return detail(db, user_id)


# What each action needs and does. Reasons are required: the history must say why.
TRANSITIONS: dict[StatusAction, tuple[tuple[RiderAccountStatus, ...], RiderAccountStatus]] = {
    StatusAction.ACTIVATE: ((S.PENDING_VERIFICATION,), S.ACTIVE),
    StatusAction.SUSPEND: ((S.ACTIVE,), S.SUSPENDED),
    StatusAction.REACTIVATE: ((S.SUSPENDED, S.DEACTIVATED), S.ACTIVE),
    StatusAction.DEACTIVATE: ((S.PENDING_VERIFICATION, S.ACTIVE, S.SUSPENDED), S.DEACTIVATED),
}


def change_status(db: Session, user_id: uuid.UUID, action: StatusAction, reason: str, admin: User) -> RiderDetail:
    if user_id == admin.id:
        raise Conflict("You can't change your own account")
    allowed_from, to = TRANSITIONS[action]
    with transaction(db):
        now = menu_repo.db_now(db)
        _, profile = _locked_rider(db, user_id)
        if profile.account_status not in allowed_from:
            raise Conflict(
                f"Can't {action.value.lower()} a rider who is {profile.account_status.value.replace('_', ' ').lower()}"
            )
        if to is S.ACTIVE and _verification(db, user_id).status is not VerificationStatus.VERIFIED:
            raise Conflict("Verify this rider's documents before activating the account")
        carrying = _carrying(db, user_id)
        if to is S.DEACTIVATED and carrying:
            raise Conflict("This rider is carrying a delivery. Deactivate once it's delivered, or suspend now")
        _record(db, profile, to, reason, admin)
        if to is not S.ACTIVE:
            # No new work from now: open offers lapse at once. A rider mid-trip
            # (suspension only) finishes it; the food still needs delivering.
            db.execute(
                update(RiderAssignment)
                .where(RiderAssignment.rider_id == user_id, RiderAssignment.status == AssignmentStatus.OFFERED)
                .values(status=AssignmentStatus.EXPIRED, responded_at=now, reason=f"Rider account {to.value.lower()}")
            )
            if not carrying:
                profile.is_online = False
    log_event(log, logging.INFO, "rider status changed", user_id=user_id, by=admin.id, to=to.value)
    if to is not S.ACTIVE:
        from app.modules.delivery.dispatcher import kick

        kick(db)  # a lapsed offer goes to someone else now
    return detail(db, user_id)


def start_active(db: Session, user: User, reason: str) -> RiderProfile:
    """Seed and tests: a rider who is verified and active from the start (no admin)."""
    profile = profile_for(db, user, lock=True)
    v = _verification(db, user.id)
    v.status = VerificationStatus.VERIFIED
    if profile.account_status is not S.ACTIVE:
        _record(db, profile, S.ACTIVE, reason, None)
    return profile


# ---------- the directory ----------


def _columns(now, cfg):
    """One row per rider with delivery counts, as SQL, so filtering, sorting and
    paging all happen in the database however many riders there are."""
    stats = (
        select(
            Order.rider_id.label("rider_id"),
            func.count().label("total"),
            func.count().filter(Order.status == OrderStatus.DELIVERED).label("completed"),
            func.count().filter(Order.status.in_(FAILED)).label("cancelled"),
        )
        .where(Order.rider_id.is_not(None))
        .group_by(Order.rider_id)
        .subquery()
    )
    busy = exists().where(
        RiderAssignment.rider_id == RiderProfile.user_id, RiderAssignment.status == AssignmentStatus.ACCEPTED
    ) | exists().where(Order.rider_id == RiderProfile.user_id, Order.status.in_(ACTIVE))
    fresh = and_(RiderProfile.is_online, RiderProfile.last_seen_at >= now - timedelta(minutes=cfg.rider_stale_minutes))
    availability = case(
        (RiderProfile.account_status == S.PENDING_VERIFICATION, literal(Availability.PENDING.value)),
        (RiderProfile.account_status == S.SUSPENDED, literal(Availability.SUSPENDED.value)),
        (RiderProfile.account_status == S.DEACTIVATED, literal(Availability.DEACTIVATED.value)),
        (busy, literal(Availability.ON_DELIVERY.value)),
        (fresh, literal(Availability.AVAILABLE.value)),
        else_=literal(Availability.OFFLINE.value),
    ).label("availability")
    verification = func.coalesce(RiderVerification.status, VerificationStatus.NOT_SUBMITTED).label("verification")
    total = func.coalesce(stats.c.total, 0).label("total")
    completed = func.coalesce(stats.c.completed, 0).label("completed")
    cancelled = func.coalesce(stats.c.cancelled, 0).label("cancelled")
    on_delivery = busy.label("on_delivery")
    query = (
        select(RiderProfile, User, verification, total, completed, cancelled, availability, on_delivery)
        .join(User, User.id == RiderProfile.user_id)
        .outerjoin(RiderVerification, RiderVerification.user_id == RiderProfile.user_id)
        .outerjoin(stats, stats.c.rider_id == RiderProfile.user_id)
        .where(User.role == Role.RIDER)
    )
    return query, {
        "availability": availability,
        "verification": verification,
        "total": total,
        "completed": completed,
        "cancelled": cancelled,
    }


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row(r) -> RiderRow:
    profile, user = r[0], r[1]
    return RiderRow(
        user_id=user.id,
        rider_code=profile.rider_code,
        name=user.name,
        email=user.email,
        phone=user.phone,
        avatar_url=None,  # needs file storage; the app shows initials
        rating_avg=profile.rating,  # None until rating_min_count customers have rated
        rating_count=profile.rating_count,
        total_deliveries=r.total,
        completed_deliveries=r.completed,
        cancelled_deliveries=r.cancelled,
        availability=Availability(r.availability),
        on_delivery=bool(r.on_delivery),
        account_status=profile.account_status,
        verification_status=VerificationStatus(r.verification),
        vehicle=profile.vehicle,
        is_demo_fleet=user.email.endswith("@" + FLEET_DOMAIN),
        last_seen_at=profile.last_seen_at,
        joined_at=profile.joined_at,
    )


def directory(
    db: Session,
    q: str | None = None,
    availability: list[Availability] | None = None,
    verification: VerificationStatus | None = None,
    demo_fleet: bool | None = None,
    sort: DirectorySort = DirectorySort.JOINED,
    descending: bool = True,
    page: int = 1,
    page_size: int = 20,
) -> RiderDirectoryPage:
    with transaction(db):
        now = menu_repo.db_now(db)
        query, c = _columns(now, get_config(db))
        if q and q.strip():
            text = q.strip()
            pattern = f"%{_escape_like(text)}%"
            conditions = [
                User.name.ilike(pattern, escape="\\"),
                User.email.ilike(pattern, escape="\\"),
                RiderProfile.rider_code.ilike(pattern, escape="\\"),
            ]
            digits = re.sub(r"\D", "", text)
            if len(digits) >= 4:  # a phone search: match the digits wherever they are
                conditions.append(User.phone.like(f"%{digits}%"))
            query = query.where(or_(*conditions))
        if availability:
            query = query.where(c["availability"].in_([a.value for a in availability]))
        if verification is not None:
            query = query.where(c["verification"] == verification)
        if demo_fleet is not None:
            fleet = User.email.like(f"%@{FLEET_DOMAIN}")
            query = query.where(fleet if demo_fleet else ~fleet)

        total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
        key = {
            DirectorySort.NAME: User.name,
            DirectorySort.RIDER_ID: RiderProfile.rider_code,
            DirectorySort.JOINED: RiderProfile.joined_at,
            DirectorySort.LAST_SEEN: RiderProfile.last_seen_at,
            DirectorySort.TOTAL: c["total"],
            DirectorySort.COMPLETED: c["completed"],
            DirectorySort.CANCELLED: c["cancelled"],
            # The average once enough people have rated; riders with too few sort last.
            DirectorySort.RATING: case(
                (
                    RiderProfile.rating_count >= get_settings().rating_min_count,
                    cast(RiderProfile.rating_sum, Numeric) / RiderProfile.rating_count,
                ),
                else_=None,
            ),
        }[sort]
        order = key.desc().nulls_last() if descending else key.asc().nulls_last()
        rows = db.execute(_page(query.order_by(order, RiderProfile.user_id), page, page_size)).all()
        return RiderDirectoryPage(items=[_row(r) for r in rows], total=total, page=page, page_size=page_size)


def _page(query: Select, page: int, size: int) -> Select:
    return query.limit(size).offset((page - 1) * size)


def summary(db: Session) -> RiderSummary:
    with transaction(db):
        now = menu_repo.db_now(db)
        query, c = _columns(now, get_config(db))
        sub = query.subquery()
        counts = dict(db.execute(select(sub.c.availability, func.count()).group_by(sub.c.availability)).all())
        waiting = db.execute(
            select(func.count())
            .select_from(RiderVerification)
            .join(User, User.id == RiderVerification.user_id)
            .where(RiderVerification.status == VerificationStatus.PENDING, User.role == Role.RIDER)
        ).scalar_one()
    return RiderSummary(
        total=sum(counts.values()),
        available=counts.get(Availability.AVAILABLE.value, 0),
        on_delivery=counts.get(Availability.ON_DELIVERY.value, 0),
        offline=counts.get(Availability.OFFLINE.value, 0),
        pending=counts.get(Availability.PENDING.value, 0),
        suspended=counts.get(Availability.SUSPENDED.value, 0),
        deactivated=counts.get(Availability.DEACTIVATED.value, 0),
        awaiting_verification=waiting,
    )


# ---------- the profile ----------


def detail(db: Session, user_id: uuid.UUID) -> RiderDetail:
    with transaction(db):
        now = menu_repo.db_now(db)
        query, _ = _columns(now, get_config(db))
        r = db.execute(query.where(RiderProfile.user_id == user_id)).first()
        if r is None:
            raise NotFound("Rider not found")
        profile = r[0]
        v = db.get(RiderVerification, user_id)
        reviewer = db.get(User, v.reviewed_by) if v and v.reviewed_by else None
        admins = User.__table__.alias("admins")
        history = db.execute(
            select(RiderStatusChange, admins.c.name)
            .outerjoin(admins, admins.c.id == RiderStatusChange.changed_by)
            .where(RiderStatusChange.user_id == user_id)
            .order_by(RiderStatusChange.created_at.desc(), RiderStatusChange.id)
        ).all()
        delivered_at = (
            select(func.max(OrderStatusEvent.created_at))
            .where(OrderStatusEvent.order_id == Order.id, OrderStatusEvent.to_status == OrderStatus.DELIVERED)
            .scalar_subquery()
        )
        recent = db.execute(
            select(Order, Restaurant.name, delivered_at)
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(Order.rider_id == user_id)
            .order_by(Order.rider_assigned_at.desc().nulls_last(), Order.created_at.desc())
            .limit(20)
        ).all()
        return RiderDetail(
            **_row(r).model_dump(),
            max_orders=profile.max_orders,
            is_online=profile.is_online,
            verification=VerificationOut(
                status=v.status if v else VerificationStatus.NOT_SUBMITTED,
                document_type=v.document_type if v else None,
                document_last4=v.document_last4 if v else None,
                vehicle_number=v.vehicle_number if v else None,
                submitted_at=v.submitted_at if v else None,
                reviewed_at=v.reviewed_at if v else None,
                reviewed_by=reviewer.name if reviewer else None,
                rejection_reason=v.rejection_reason if v else None,
            ),
            status_history=[
                StatusChangeOut(
                    from_status=h.from_status,
                    to_status=h.to_status,
                    reason=h.reason,
                    changed_by=name or "System",
                    created_at=h.created_at,
                )
                for h, name in history
            ],
            recent_deliveries=[
                DeliveryRow(
                    order_id=o.id,
                    restaurant=rname,
                    status=o.status,
                    assigned_at=o.rider_assigned_at,
                    delivered_at=at,
                    distance_km=o.distance_km,
                    rider_pay=o.rider_pay,
                )
                for o, rname, at in recent
            ],
        )
