"""Customers rating the rider who delivered their order, and admins looking into
reported problems (Rider Management, phase 2).

The same guarantees as restaurant reviews (reviews/service.py):
  - only the customer of a DELIVERED order that had a rider, within
    review_window_days of delivery; anyone else gets 404 (not 403), so the
    API doesn't confirm someone else's order exists;
  - one rating per order: a UNIQUE constraint, so two submissions at once
    can't both land (the loser gets 409);
  - the rider's running totals change with ONE atomic UPDATE in the same
    transaction as the review, and the recount job (recompute_ratings) checks
    them against the reviews.

A report ("problem with the delivery") is an investigation signal for an
admin. It never changes the rider's status by itself, and a rating alone
never suspends anyone: a person decides, with the history in front of them.
"""

import logging
import uuid
from datetime import timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.config import Settings, get_settings
from app.core.exceptions import Conflict, NotFound, Unprocessable
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.delivery.model import ReportStatus, RiderProfile, RiderReportEvent, RiderReview
from app.modules.delivery.rider_review_schema import (
    AdminRiderReview,
    RatingSummary,
    ReportEventOut,
    ReportQueuePage,
    RiderReviewCreate,
    RiderReviewOut,
    RiderReviewsPage,
)
from app.modules.menu.repository import db_now
from app.modules.orders.model import Order, OrderStatus, OrderStatusEvent
from app.modules.users.model import Role, User

log = logging.getLogger("quickserve.rider_reviews")

OPEN_STATES = (ReportStatus.OPEN, ReportStatus.INVESTIGATING)
# Where a report can go next. Closed reports can be reopened for another look.
NEXT: dict[ReportStatus, tuple[ReportStatus, ...]] = {
    ReportStatus.OPEN: (ReportStatus.INVESTIGATING, ReportStatus.RESOLVED, ReportStatus.DISMISSED),
    ReportStatus.INVESTIGATING: (ReportStatus.INVESTIGATING, ReportStatus.RESOLVED, ReportStatus.DISMISSED),
    ReportStatus.RESOLVED: (ReportStatus.INVESTIGATING,),
    ReportStatus.DISMISSED: (ReportStatus.INVESTIGATING,),
}


def _own(review: RiderReview) -> RiderReviewOut:
    return RiderReviewOut(
        id=review.id,
        order_id=review.order_id,
        rating=review.rating,
        comment=review.comment,
        problem_category=review.problem_category,
        created_at=review.created_at,
    )


def _order_for(db: Session, order_id: uuid.UUID, user: User) -> Order:
    order = db.get(Order, order_id)
    if order is None or user.role is not Role.CUSTOMER or order.customer_id != user.id:
        raise NotFound("Order not found")
    return order


def create(
    db: Session, order_id: uuid.UUID, body: RiderReviewCreate, user: User, settings: Settings | None = None
) -> RiderReviewOut:
    settings = settings or get_settings()
    order = _order_for(db, order_id, user)
    if order.status is not OrderStatus.DELIVERED:
        raise Unprocessable("You can rate the rider once the order has been delivered")
    if order.rider_id is None:
        raise Unprocessable("This order had no rider to rate")
    delivered_at = db.execute(
        select(OrderStatusEvent.created_at).where(
            OrderStatusEvent.order_id == order.id, OrderStatusEvent.to_status == OrderStatus.DELIVERED
        )
    ).scalar_one()
    if db_now(db) - delivered_at > timedelta(days=settings.review_window_days):
        raise Unprocessable(f"Ratings close {settings.review_window_days} days after delivery")

    problem = body.problem
    review = RiderReview(
        order_id=order.id,
        rider_id=order.rider_id,
        customer_id=user.id,
        rating=body.rating,
        comment=body.comment.strip(),
        problem_category=problem.category if problem else None,
        problem_details=(problem.details.strip() or None) if problem else None,
        report_status=ReportStatus.OPEN if problem else None,
    )
    try:
        with transaction(db):
            db.add(review)
            db.flush()  # a second rating for this order fails HERE, before the totals move
            db.execute(
                update(RiderProfile)
                .where(RiderProfile.user_id == order.rider_id)
                .values(
                    rating_count=RiderProfile.rating_count + 1,
                    rating_sum=RiderProfile.rating_sum + body.rating,
                )
            )
            if problem:
                db.add(
                    RiderReportEvent(
                        review_id=review.id,
                        from_status=None,
                        to_status=ReportStatus.OPEN,
                        note=f"Reported by the customer: {problem.category.value.replace('_', ' ').lower()}",
                        admin_id=None,
                    )
                )
    except IntegrityError as e:
        if getattr(e.orig.diag, "constraint_name", None) == "uq_rider_reviews_order_id":
            raise Conflict("You've already rated the rider for this order") from None
        raise
    log_event(log, logging.INFO, "rider rated", rider_id=order.rider_id, stars=body.rating, reported=bool(problem))
    return _own(review)


def mine(db: Session, order_id: uuid.UUID, user: User) -> RiderReviewOut:
    order = _order_for(db, order_id, user)
    review = db.execute(select(RiderReview).where(RiderReview.order_id == order.id)).scalar_one_or_none()
    if review is None:
        raise NotFound("You haven't rated the rider for this order")
    return _own(review)


# ---------- for admins ----------


def summary(db: Session, rider_id: uuid.UUID) -> RatingSummary:
    profile = db.get(RiderProfile, rider_id)
    if profile is None:
        raise NotFound("Rider not found")
    counts = dict(
        db.execute(
            select(RiderReview.rating, func.count())
            .where(RiderReview.rider_id == rider_id)
            .group_by(RiderReview.rating)
        ).all()
    )
    complaints, still_open = db.execute(
        select(
            func.count().filter(RiderReview.problem_category.is_not(None)),
            func.count().filter(RiderReview.report_status.in_(OPEN_STATES)),
        ).where(RiderReview.rider_id == rider_id)
    ).one()
    return RatingSummary(
        rating=profile.rating,
        rating_count=profile.rating_count,
        distribution={stars: counts.get(stars, 0) for stars in range(5, 0, -1)},
        complaints=complaints,
        open_reports=still_open,
    )


def _admin_rows(db: Session, stmt) -> list[AdminRiderReview]:
    customer = aliased(User)
    rider = aliased(User)
    rows = db.execute(
        stmt.add_columns(customer.name, rider.name, RiderProfile.rider_code)
        .join(customer, customer.id == RiderReview.customer_id)
        .join(rider, rider.id == RiderReview.rider_id)
        .join(RiderProfile, RiderProfile.user_id == RiderReview.rider_id)
    ).all()
    ids = [r[0].id for r in rows]
    admins = aliased(User)
    events: dict[uuid.UUID, list[ReportEventOut]] = {i: [] for i in ids}
    if ids:
        for e, name in db.execute(
            select(RiderReportEvent, admins.name)
            .outerjoin(admins, admins.id == RiderReportEvent.admin_id)
            .where(RiderReportEvent.review_id.in_(ids))
            .order_by(RiderReportEvent.created_at, RiderReportEvent.id)
        ).all():
            events[e.review_id].append(
                ReportEventOut(
                    from_status=e.from_status,
                    to_status=e.to_status,
                    note=e.note,
                    by=name or "Customer",
                    created_at=e.created_at,
                )
            )
    return [
        AdminRiderReview(
            id=r.id,
            order_id=r.order_id,
            rider_id=r.rider_id,
            rider_name=rider_name,
            rider_code=code,
            customer_id=r.customer_id,
            customer_name=customer_name,
            rating=r.rating,
            comment=r.comment,
            problem_category=r.problem_category,
            problem_details=r.problem_details,
            report_status=r.report_status,
            created_at=r.created_at,
            events=events[r.id],
        )
        for r, customer_name, rider_name, code in rows
    ]


def rider_reviews(
    db: Session,
    rider_id: uuid.UUID,
    stars: int | None = None,
    reported: bool | None = None,
    page: int = 1,
    page_size: int = 20,
) -> RiderReviewsPage:
    with transaction(db):
        overview = summary(db, rider_id)
        now = db_now(db)
        base = select(RiderReview).where(RiderReview.rider_id == rider_id)
        if stars is not None:
            base = base.where(RiderReview.rating == stars)
        if reported is not None:
            base = base.where(
                RiderReview.problem_category.is_not(None) if reported else RiderReview.problem_category.is_(None)
            )
        total = db.execute(select(func.count()).select_from(base.subquery())).scalar_one()
        items = _admin_rows(
            db,
            base.order_by(RiderReview.created_at.desc(), RiderReview.id)
            .limit(page_size)
            .offset((page - 1) * page_size),
        )
        negative = _admin_rows(
            db,
            select(RiderReview)
            .where(
                RiderReview.rider_id == rider_id,
                RiderReview.rating <= 2,
                RiderReview.created_at >= now - timedelta(days=30),
            )
            .order_by(RiderReview.created_at.desc(), RiderReview.id)
            .limit(5),
        )
    return RiderReviewsPage(
        summary=overview, recent_negative=negative, items=items, total=total, page=page, page_size=page_size
    )


def report_queue(
    db: Session, statuses: list[ReportStatus] | None = None, page: int = 1, page_size: int = 20
) -> ReportQueuePage:
    """Reported deliveries across all riders: the open ones first, oldest first
    (the longest-waiting customer gets looked at first)."""
    wanted = statuses or list(OPEN_STATES)
    with transaction(db):
        base = select(RiderReview).where(RiderReview.report_status.in_(wanted))
        total = db.execute(select(func.count()).select_from(base.subquery())).scalar_one()
        items = _admin_rows(
            db, base.order_by(RiderReview.created_at, RiderReview.id).limit(page_size).offset((page - 1) * page_size)
        )
        counts = dict(
            db.execute(
                select(RiderReview.report_status, func.count())
                .where(RiderReview.report_status.in_(OPEN_STATES))
                .group_by(RiderReview.report_status)
            ).all()
        )
    return ReportQueuePage(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        open=counts.get(ReportStatus.OPEN, 0),
        investigating=counts.get(ReportStatus.INVESTIGATING, 0),
    )


def update_report(db: Session, review_id: uuid.UUID, to: ReportStatus, note: str, admin: User) -> AdminRiderReview:
    with transaction(db):
        review = db.execute(
            select(RiderReview).where(RiderReview.id == review_id).with_for_update()
        ).scalar_one_or_none()
        if review is None or review.report_status is None:
            raise NotFound("Report not found")
        if review.rider_id == admin.id:
            raise Conflict("You can't investigate a report about yourself")
        if to not in NEXT[review.report_status]:
            raise Conflict(
                f"A {review.report_status.value.lower()} report can't be marked {to.value.lower()}"
                + (" (reopen it first)" if review.report_status not in OPEN_STATES else "")
            )
        db.add(
            RiderReportEvent(
                review_id=review.id, from_status=review.report_status, to_status=to, note=note, admin_id=admin.id
            )
        )
        review.report_status = to
    log_event(log, logging.INFO, "rider report updated", review_id=review_id, by=admin.id, to=to.value)
    with transaction(db):
        return _admin_rows(db, select(RiderReview).where(RiderReview.id == review_id))[0]


# ---------- the reconciliation job ----------

RECOUNT_SQL = text(
    """
    WITH truth AS (
        SELECT p.user_id, count(v.id) AS n, coalesce(sum(v.rating), 0) AS total
        FROM rider_profiles p
        LEFT JOIN rider_reviews v ON v.rider_id = p.user_id
        GROUP BY p.user_id
    )
    UPDATE rider_profiles
    SET rating_count = truth.n, rating_sum = truth.total
    FROM truth
    WHERE rider_profiles.user_id = truth.user_id
      AND (rider_profiles.rating_count, rider_profiles.rating_sum) IS DISTINCT FROM (truth.n, truth.total)
    RETURNING rider_profiles.user_id
    """
)


def recount(db: Session) -> tuple[int, int]:
    """Recount every rider's totals from their reviews; (checked, corrected).
    Locks the profile rows first, so a rating arriving mid-job waits and adds on top."""
    with transaction(db):
        checked = len(db.execute(select(RiderProfile.user_id).order_by(RiderProfile.user_id).with_for_update()).all())
        corrected = db.execute(RECOUNT_SQL).scalars().all()
    for rider_id in corrected:
        log_event(log, logging.WARNING, "rider_rating_totals_corrected", rider_id=str(rider_id))
    return checked, len(corrected)


def problem_counts(db: Session, since, until) -> dict:
    """Admins (Review Intelligence): rider reviews in a period, and how many came
    with each problem the customer picked. The customer chose the category, so
    no labelling is needed; percentages are of all rider reviews in the period."""
    total, avg = db.execute(
        select(func.count(), func.avg(RiderReview.rating)).where(
            RiderReview.created_at >= since, RiderReview.created_at < until
        )
    ).one()
    rows = db.execute(
        select(RiderReview.problem_category, func.count())
        .where(
            RiderReview.created_at >= since,
            RiderReview.created_at < until,
            RiderReview.problem_category.is_not(None),
        )
        .group_by(RiderReview.problem_category)
        .order_by(func.count().desc())
    ).all()
    return {
        "reviews": total,
        "average_rating": round(float(avg), 2) if avg is not None else None,
        "problems": [
            {"problem": cat.value, "reports": n, "percent": round(100 * n / total, 1) if total else None}
            for cat, n in rows
        ],
    }
