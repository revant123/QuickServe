"""Shapes for rider ratings, reviews and reports (Rider Management, phase 2)."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from app.modules.delivery.model import ProblemCategory, ReportStatus


class ProblemIn(BaseModel):
    category: ProblemCategory
    details: str = Field(default="", max_length=500)


class RiderReviewCreate(BaseModel):
    rating: int = Field(ge=1, le=5, description="1 to 5 stars")
    comment: str = Field(default="", max_length=500)
    # Optional: "report a problem with the delivery". Goes to an admin to look into.
    problem: ProblemIn | None = None


class RiderReviewOut(BaseModel):
    """The customer's own rating, as they see it."""

    id: uuid.UUID
    order_id: uuid.UUID
    rating: int
    comment: str
    problem_category: ProblemCategory | None
    created_at: datetime


class RatingSummary(BaseModel):
    rating: Decimal | None  # null until enough customers have rated (rating_min_count)
    rating_count: int
    distribution: dict[int, int]  # stars -> how many, 5 down to 1
    complaints: int  # ratings that came with a report, ever
    open_reports: int  # reports still OPEN or INVESTIGATING


class ReportEventOut(BaseModel):
    from_status: ReportStatus | None
    to_status: ReportStatus
    note: str
    by: str  # an admin's name, or "Customer" for the report itself
    created_at: datetime


class AdminRiderReview(BaseModel):
    """A rider review as an admin sees it: who wrote it (to follow up) and its investigation."""

    id: uuid.UUID
    order_id: uuid.UUID
    rider_id: uuid.UUID
    rider_name: str
    rider_code: str
    customer_id: uuid.UUID
    customer_name: str
    rating: int
    comment: str
    problem_category: ProblemCategory | None
    problem_details: str | None
    report_status: ReportStatus | None
    created_at: datetime
    events: list[ReportEventOut]  # oldest first; empty unless reported


class RiderReviewsPage(BaseModel):
    summary: RatingSummary
    recent_negative: list[AdminRiderReview]  # 1-2 stars in the last 30 days, newest first (at most 5)
    items: list[AdminRiderReview]
    total: int
    page: int
    page_size: int


class ReportQueuePage(BaseModel):
    items: list[AdminRiderReview]
    total: int
    page: int
    page_size: int
    open: int  # across all riders, for the sidebar badge
    investigating: int


class ReportUpdateIn(BaseModel):
    status: ReportStatus
    # Always required: the investigation history has to say what was found or done.
    note: str = Field(min_length=5, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v
