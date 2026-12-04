"""Ratings and reviews (Phase 12).

A review belongs to an ORDER, not just to a restaurant: only someone who
actually received food from the restaurant can rate it, and only once per
order. Zomato and Swiggy both ask for the rating on the order screen for
exactly this reason: it keeps out reviews from people who never ordered.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, SmallInteger, String, func, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, UUIDPrimaryKey


class Review(UUIDPrimaryKey, Base):
    __tablename__ = "reviews"

    # unique=True: one review per order, guaranteed by the database. Two taps on
    # "Submit" at the same moment can't both get in, whatever the code does.
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), unique=True)
    restaurant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id"))
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    rating: Mapped[int] = mapped_column(SmallInteger)
    comment: Mapped[str] = mapped_column(String(500), default="", server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating_1_to_5"),
        # The restaurant page lists its newest reviews first: this index returns
        # them already in that order, so there's no sort step.
        Index("ix_reviews_restaurant_newest", "restaurant_id", text("created_at DESC")),
    )


class ReviewLabel(Base):
    """What a review talks about, decided once (agentic AI, phase 4).

    The model (or the keyword fallback) only sorts a review into fixed
    categories and a sentiment; every count and percentage is then plain SQL
    over these rows, so the numbers an owner sees never depend on a model
    doing arithmetic. A review can be about several things ("cold and
    late"), hence a list. Star-only reviews get a label too (no categories,
    sentiment from the stars), so the job never looks at them again.
    """

    __tablename__ = "review_labels"

    review_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"), primary_key=True)
    categories: Mapped[list[str]] = mapped_column(ARRAY(String(30)), default=list, server_default=text("'{}'"))
    sentiment: Mapped[str] = mapped_column(String(10))  # POSITIVE, NEUTRAL, NEGATIVE
    # stars (no text), keywords-v1, or llm:<model>. A keyword label is upgraded
    # by the model later when the daily budget allows.
    labeller: Mapped[str] = mapped_column(String(80))
    labelled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_review_labels_labeller", "labeller"),)


class ReviewIssueNotice(UUIDPrimaryKey, Base):
    """A store's managers were told that one complaint keeps coming up
    ("3 reviews this week mention cold food"). Kept so each store and
    category is notified at most once per window, not on every pass."""

    __tablename__ = "review_issue_notices"

    restaurant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(30))
    reviews: Mapped[int] = mapped_column(Integer)  # how many negative reviews, when notified
    window_days: Mapped[int] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_review_issue_notices_store", "restaurant_id", "category", text("created_at DESC")),)
