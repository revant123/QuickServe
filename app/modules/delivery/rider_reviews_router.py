"""Rider ratings: customers rate their rider; admins work through reported problems."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth.dependencies import get_current_user, require_roles
from app.modules.delivery import rider_reviews
from app.modules.delivery.model import ReportStatus
from app.modules.delivery.rider_review_schema import (
    AdminRiderReview,
    ReportQueuePage,
    ReportUpdateIn,
    RiderReviewCreate,
    RiderReviewOut,
)
from app.modules.users.model import Role, User

router = APIRouter(tags=["rider ratings"])


@router.post("/orders/{order_id}/rider-review", response_model=RiderReviewOut, status_code=201)
def rate_rider(
    order_id: uuid.UUID, body: RiderReviewCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """The customer of a DELIVERED order rates its rider, once, within a few days.
    An optional `problem` reports something for QuickServe to look into."""
    return rider_reviews.create(db, order_id, body, user)


@router.get("/orders/{order_id}/rider-review", response_model=RiderReviewOut)
def my_rider_rating(order_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The customer's own rating of this order's rider; 404 if they haven't rated."""
    return rider_reviews.mine(db, order_id, user)


@router.get("/admin/rider-reports", response_model=ReportQueuePage, tags=["admin: riders"])
def report_queue(
    status: list[ReportStatus] | None = Query(default=None, description="Default: OPEN and INVESTIGATING"),
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(Role.ADMIN)),
):
    """Admins. Reported deliveries across all riders, oldest first."""
    return rider_reviews.report_queue(db, status, page, page_size)


@router.patch("/admin/rider-reports/{review_id}", response_model=AdminRiderReview, tags=["admin: riders"])
def update_report(
    review_id: uuid.UUID,
    body: ReportUpdateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(Role.ADMIN)),
):
    """Admins. Move a report along (investigating, resolved, dismissed, or reopen)
    with a note; every step is kept. Never changes the rider's account by itself."""
    return rider_reviews.update_report(db, review_id, body.status, body.note, admin)
