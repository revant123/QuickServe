"""Admin Rider Management API. Every route here is for admins only."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth.dependencies import require_roles
from app.modules.delivery import rider_accounts, rider_reviews
from app.modules.delivery.model import VerificationStatus
from app.modules.delivery.rider_admin_schema import (
    Availability,
    DirectorySort,
    OnboardIn,
    RiderDetail,
    RiderDirectoryPage,
    RiderSummary,
    StatusChangeIn,
    VerificationDecisionIn,
)
from app.modules.delivery.rider_review_schema import RiderReviewsPage
from app.modules.users.model import Role, User

router = APIRouter(prefix="/admin/riders", tags=["admin: riders"])
admin_only = require_roles(Role.ADMIN)


@router.get("", response_model=RiderDirectoryPage)
def list_riders(
    q: str | None = Query(default=None, max_length=100, description="Name, email, phone or rider ID (QSR-1001)"),
    availability: list[Availability] | None = Query(default=None),
    verification: VerificationStatus | None = None,
    demo_fleet: bool | None = Query(default=None, description="true: only the simulated fleet; false: exclude it"),
    sort: DirectorySort = DirectorySort.JOINED,
    descending: bool = True,
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Admins. The rider directory: search, filter, sort, page."""
    return rider_accounts.directory(db, q, availability, verification, demo_fleet, sort, descending, page, page_size)


@router.get("/summary", response_model=RiderSummary)
def rider_summary(db: Session = Depends(get_db), _: User = Depends(admin_only)):
    """Admins. Counts for the statistics cards."""
    return rider_accounts.summary(db)


@router.post("/onboard", response_model=RiderDetail, status_code=201)
def onboard_rider(body: OnboardIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)):
    """Admins. Turn an existing customer into a rider waiting for verification
    (same account). 409 if they have an order in progress or the phone is taken."""
    return rider_accounts.onboard(db, body, admin)


@router.get("/{user_id}", response_model=RiderDetail)
def rider_profile(user_id: uuid.UUID, db: Session = Depends(get_db), _: User = Depends(admin_only)):
    """Admins. One rider's profile: details, verification, status history, recent deliveries."""
    return rider_accounts.detail(db, user_id)


@router.get("/{user_id}/reviews", response_model=RiderReviewsPage)
def rider_ratings(
    user_id: uuid.UUID,
    stars: int | None = Query(default=None, ge=1, le=5),
    reported: bool | None = Query(default=None, description="true: only reviews with a report"),
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Admins. A rider's rating summary, star distribution, recent negative
    reviews, and full review history with who wrote each (to follow up)."""
    return rider_reviews.rider_reviews(db, user_id, stars, reported, page, page_size)


@router.post("/{user_id}/verification", response_model=RiderDetail)
def review_verification(
    user_id: uuid.UUID, body: VerificationDecisionIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)
):
    """Admins. Approve (and activate a pending rider) or reject (reason required)."""
    return rider_accounts.review_verification(db, user_id, body.approve, body.reason, admin)


@router.post("/{user_id}/status", response_model=RiderDetail)
def change_rider_status(
    user_id: uuid.UUID, body: StatusChangeIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)
):
    """Admins. Activate, suspend, reactivate or deactivate, with a reason.
    Records are never deleted; a suspended rider finishes a trip already in hand."""
    return rider_accounts.change_status(db, user_id, body.action, body.reason, admin)
