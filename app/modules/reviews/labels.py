"""Review categories, the keyword labeller, and the numbers owners see
(agentic AI, phase 4). No LLM and no SDK import here: labelling.py decides who
labels a review; everything in this file is deterministic.

Eight categories, chosen from what food-delivery reviews complain about:

    TASTE          flavour, freshness, too salty / spicy / bland
    TEMPERATURE    arrived cold or lukewarm
    PORTION        quantity for the price
    PACKAGING      spilled, leaking, badly packed
    WRONG_ITEM     something missing or the wrong dish
    LATE           took too long
    VALUE          price, value for money
    HYGIENE        hair, insects, smell, cleanliness

Percentages are "of the reviews with a comment in the period that have been
labelled", so a review waiting for its label doesn't count as "not about
cold food".
"""

import re
import uuid
from datetime import datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.numbers import percent
from app.modules.outbox import service as outbox
from app.modules.restaurants.model import Restaurant
from app.modules.reviews.model import Review, ReviewIssueNotice, ReviewLabel
from app.modules.stores.access import manager_ids

CATEGORIES: dict[str, str] = {
    "TASTE": "taste",
    "TEMPERATURE": "food arriving cold",
    "PORTION": "portion size",
    "PACKAGING": "packaging",
    "WRONG_ITEM": "missing or wrong items",
    "LATE": "late delivery",
    "VALUE": "value for money",
    "HYGIENE": "hygiene",
}
SENTIMENTS = ("POSITIVE", "NEUTRAL", "NEGATIVE")
KEYWORDS_LABELLER = "keywords-v1"
STARS_LABELLER = "stars"

# Word stems, English and common Hinglish. Crude on purpose: a fallback for when
# there's no model (or no budget left today); the model's label replaces it later.
_WORDS: dict[str, tuple[str, ...]] = {
    "TASTE": (
        "taste",
        "tasty",
        "tasteless",
        "bland",
        "salty",
        "spicy",
        "delicious",
        "flavour",
        "flavor",
        "stale",
        "swad",
        "yummy",
        "oily",
        "undercooked",
        "overcooked",
        "burnt",
        "raw",
    ),
    "TEMPERATURE": ("cold", "thanda", "thandi", "lukewarm", "not hot", "warm"),
    "PORTION": ("portion", "quantity", "small", "tiny", "less food", "too little", "kam", "generous"),
    "PACKAGING": ("packag", "packing", "spill", "leak", "seal", "container", "box was", "messy"),
    "WRONG_ITEM": ("missing", "wrong", "forgot", "not included", "different dish", "incomplete"),
    "LATE": ("late", "delay", "took long", "took forever", "waited", "slow", "hour", "der se"),
    "VALUE": ("price", "expensive", "costly", "overpriced", "value", "worth", "cheap", "mehenga", "mehnga"),
    "HYGIENE": ("hair", "insect", "cockroach", "fly ", "dirty", "smell", "hygien", "unclean", "worm"),
}
_PATTERNS = {cat: re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE) for cat, words in _WORDS.items()}


def sentiment_from_stars(rating: int) -> str:
    return "POSITIVE" if rating >= 4 else "NEUTRAL" if rating == 3 else "NEGATIVE"


def keyword_label(rating: int, comment: str) -> tuple[list[str], str]:
    """(categories, sentiment) for one review, without a model."""
    return [cat for cat, pattern in _PATTERNS.items() if pattern.search(comment or "")], sentiment_from_stars(rating)


def save(db: Session, review_id: uuid.UUID, categories: list[str], sentiment: str, labeller: str) -> None:
    """Insert or replace one review's label, inside the caller's transaction."""
    cats = sorted({c for c in categories if c in CATEGORIES})
    label = db.get(ReviewLabel, review_id)
    if label is None:
        db.add(ReviewLabel(review_id=review_id, categories=cats, sentiment=sentiment, labeller=labeller))
    else:
        label.categories, label.sentiment, label.labeller, label.labelled_at = cats, sentiment, labeller, func.now()


# ---------- what owners see ----------

_PHONE = re.compile(r"\+?\d[\d\s-]{6,}\d")
_EMAIL = re.compile(r"\S+@\S+")


def excerpt(text: str, limit: int = 120) -> str:
    """A short quote with phone numbers and emails masked. Reviews carry no
    customer name; this keeps anything personal typed into one out too."""
    text = _EMAIL.sub("[email]", _PHONE.sub("[number]", " ".join(text.split())))
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class CategoryCount(BaseModel):
    category: str  # TEMPERATURE
    label: str  # "food arriving cold"
    mentions: int  # labelled reviews with a comment that are about this
    negative: int  # ... and negative
    positive: int
    negative_percent: float | None  # of labelled reviews with a comment
    negative_previous: int  # negative mentions in the period before, for a trend
    quotes: list[str]  # up to 2 recent negative ones, shortened, personal details masked


class ReviewSummary(BaseModel):
    days: int
    reviews: int  # all reviews in the period
    average_rating: float | None
    with_comment: int
    labelled_with_comment: int  # the base for every percentage
    waiting_for_label: int
    sentiment: dict[str, int]  # of labelled reviews with a comment
    categories: list[CategoryCount]  # most negative mentions first; only those mentioned


def summary(db: Session, store_id: uuid.UUID, days: int, now: datetime) -> ReviewSummary:
    since, before = now - timedelta(days=days), now - timedelta(days=2 * days)
    in_period = (Review.restaurant_id == store_id) & (Review.created_at >= since) & (Review.created_at < now)
    has_comment = Review.comment != ""
    total, avg, with_comment = db.execute(
        select(func.count(), func.avg(Review.rating), func.count().filter(has_comment)).where(in_period)
    ).one()
    labelled = db.execute(
        select(ReviewLabel.sentiment, func.count())
        .join(Review, Review.id == ReviewLabel.review_id)
        .where(in_period, has_comment)
        .group_by(ReviewLabel.sentiment)
    ).all()
    sentiment = {s: 0 for s in SENTIMENTS} | dict(labelled)
    base = sum(sentiment.values())

    cat = func.unnest(ReviewLabel.categories).label("category")
    per_cat = (
        select(Review.id, Review.created_at, Review.comment, ReviewLabel.sentiment, cat)
        .join(ReviewLabel, ReviewLabel.review_id == Review.id)
        .where(Review.restaurant_id == store_id, Review.created_at >= before, Review.created_at < now, has_comment)
    )
    counts: dict[str, dict] = {}
    for _, created, comment, sent, category in db.execute(per_cat.order_by(Review.created_at.desc())).all():
        c = counts.setdefault(category, {"mentions": 0, "negative": 0, "positive": 0, "previous": 0, "quotes": []})
        if created >= since:
            c["mentions"] += 1
            c["negative"] += sent == "NEGATIVE"
            c["positive"] += sent == "POSITIVE"
            if sent == "NEGATIVE" and len(c["quotes"]) < 2:
                c["quotes"].append(excerpt(comment))
        elif sent == "NEGATIVE":
            c["previous"] += 1
    categories = [
        CategoryCount(
            category=k,
            label=CATEGORIES.get(k, k.lower()),
            mentions=v["mentions"],
            negative=v["negative"],
            positive=v["positive"],
            negative_percent=percent(v["negative"], base),
            negative_previous=v["previous"],
            quotes=v["quotes"],
        )
        for k, v in counts.items()
        if v["mentions"] or v["previous"]
    ]
    categories.sort(key=lambda c: (-c.negative, -c.mentions, c.category))
    return ReviewSummary(
        days=days,
        reviews=total,
        average_rating=round(float(avg), 2) if avg is not None else None,
        with_comment=with_comment,
        labelled_with_comment=base,
        waiting_for_label=with_comment - base,
        sentiment=sentiment,
        categories=categories,
    )


class StoreIssue(BaseModel):
    store_id: uuid.UUID
    store: str
    negative: int
    negative_percent: float | None  # of that store's labelled reviews with a comment


def stores_with_issue(db: Session, category: str, days: int, now: datetime, limit: int = 10) -> list[StoreIssue]:
    """Admins: the stores with the most negative reviews about one thing."""
    since = now - timedelta(days=days)
    in_period = (Review.created_at >= since) & (Review.created_at < now) & (Review.comment != "")
    bases = dict(
        db.execute(
            select(Review.restaurant_id, func.count())
            .join(ReviewLabel, ReviewLabel.review_id == Review.id)
            .where(in_period)
            .group_by(Review.restaurant_id)
        ).all()
    )
    rows = db.execute(
        select(Review.restaurant_id, Restaurant.name, func.count())
        .join(ReviewLabel, ReviewLabel.review_id == Review.id)
        .join(Restaurant, Restaurant.id == Review.restaurant_id)
        .where(in_period, ReviewLabel.sentiment == "NEGATIVE", ReviewLabel.categories.contains([category]))
        .group_by(Review.restaurant_id, Restaurant.name)
        .order_by(func.count().desc(), Restaurant.name)
        .limit(limit)
    ).all()
    return [
        StoreIssue(store_id=sid, store=name, negative=n, negative_percent=percent(n, bases.get(sid, 0)))
        for sid, name, n in rows
    ]


# ---------- recurring complaints: tell the store ----------


def notify_recurring(db: Session, now: datetime, settings: Settings | None = None) -> int:
    """For each store and category with at least `review_issue_threshold`
    negative reviews in the window, tell the store's managers, unless they were
    told about that category within the window already. Inside the caller's
    transaction. Returns how many notices were sent."""
    settings = settings or get_settings()
    days, threshold = settings.review_issue_window_days, settings.review_issue_threshold
    since = now - timedelta(days=days)
    cat = func.unnest(ReviewLabel.categories).label("category")
    flagged = (
        select(Review.restaurant_id.label("store_id"), cat)
        .join(ReviewLabel, ReviewLabel.review_id == Review.id)
        .where(Review.created_at >= since, ReviewLabel.sentiment == "NEGATIVE")
        .subquery()
    )
    rows = db.execute(
        select(flagged.c.store_id, flagged.c.category, func.count())
        .group_by(flagged.c.store_id, flagged.c.category)
        .having(func.count() >= threshold)
    ).all()
    sent = 0
    for store_id, category, n in rows:
        already = db.execute(
            select(ReviewIssueNotice.id).where(
                ReviewIssueNotice.restaurant_id == store_id,
                ReviewIssueNotice.category == category,
                ReviewIssueNotice.created_at >= since,
            )
        ).first()
        if already:
            continue
        notice = ReviewIssueNotice(restaurant_id=store_id, category=category, reviews=n, window_days=days)
        db.add(notice)
        db.flush()
        outbox.record(
            db,
            "reviews.recurring_issue",
            "restaurant",
            store_id,
            {
                "manager_ids": [str(m) for m in manager_ids(db, store_id)],
                "restaurant_name": db.get(Restaurant, store_id).name,
                "category": category,
                "label": CATEGORIES.get(category, category.lower()),
                "reviews": n,
                "days": days,
            },
        )
        sent += 1
    return sent
