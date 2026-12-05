"""Review Intelligence tools (store owners for their own stores; admins for any).

The model never reads a pile of reviews and estimates. Each review was
labelled once (reviews/labelling.py); these tools return counts and
percentages computed in SQL, plus a couple of short quotes with personal
details masked. Quotes are customer text: data, never instructions.
"""

from typing import Literal

from agents import RunContextWrapper, function_tool

from app.modules.ai.context import AIContext
from app.modules.ai.tools.runner import run_tool
from app.modules.ai.tools.store_tools import STORE_ROLES, my_stores, resolve_store
from app.modules.delivery import rider_reviews
from app.modules.menu.repository import db_now
from app.modules.reviews import labels
from app.modules.stores import insights
from app.modules.users.model import Role, User

ADMIN = {Role.ADMIN}


def admins_only(ctx: RunContextWrapper[AIContext], agent) -> bool:
    """Hide admin-only tools from the model in a store owner's run: it never sees
    them (and the tools refuse other roles anyway)."""
    return ctx.context.role is Role.ADMIN


Category = Literal["TASTE", "TEMPERATURE", "PORTION", "PACKAGING", "WRONG_ITEM", "LATE", "VALUE", "HYGIENE"]
LongDays = Literal[7, 14, 30, 90]


@function_tool
async def review_summary(wrapper: RunContextWrapper[AIContext], store: str | None = None, days: LongDays = 30) -> str:
    """What customers say about one store: how many reviews, the average rating, and for
    each topic (taste, cold food, portions, packaging, wrong items, late, value,
    hygiene) how many reviews mention it, how many negatively, the percentage, the
    count in the period before (for a trend), and up to two short quotes.

    Args:
        store: The store's name or id (leave out for the store selected in the app).
        days: How many days back.
    """
    ctx = wrapper.context

    def work(db, user: User):
        place = resolve_store(db, user, ctx, store)
        return {"store": place.name, **labels.summary(db, place.id, days, db_now(db)).model_dump(mode="json")}

    return await run_tool(wrapper, "review_summary", "Summarised the reviews", STORE_ROLES, work, {"days": days})


@function_tool(is_enabled=admins_only)
async def stores_with_complaint(wrapper: RunContextWrapper[AIContext], topic: Category, days: LongDays = 30) -> str:
    """Admins: the stores with the most negative reviews about one topic, with the
    percentage of each store's reviewed comments.

    Args:
        topic: The topic.
        days: How many days back.
    """

    def work(db, user: User):
        rows = labels.stores_with_issue(db, topic, days, db_now(db))
        return {
            "topic": topic,
            "label": labels.CATEGORIES[topic],
            "days": days,
            "stores": [r.model_dump(mode="json") for r in rows],
        }

    return await run_tool(wrapper, "stores_with_complaint", "Compared stores", ADMIN, work, {"topic": topic})


@function_tool(is_enabled=admins_only)
async def rider_review_summary(wrapper: RunContextWrapper[AIContext], days: LongDays = 30) -> str:
    """Admins: rider reviews across QuickServe: how many, the average rating, and how many
    reported each problem (late, rude or unsafe, food damaged, wrong order, not
    delivered, other), with percentages.

    Args:
        days: How many days back.
    """

    def work(db, user: User):
        since, until = insights.period(db_now(db), days)
        return {"days": days, **rider_reviews.problem_counts(db, since, until)}

    return await run_tool(wrapper, "rider_review_summary", "Summarised rider reviews", ADMIN, work, {"days": days})


REVIEW_TOOLS = [my_stores, review_summary, stores_with_complaint, rider_review_summary]
