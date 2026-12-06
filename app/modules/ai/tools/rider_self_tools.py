"""Rider help tools: a rider's own pay, trip, account, and why offers aren't
coming. None of them takes a rider id: the rider is the person logged in, so
nobody can ask about someone else. All read-only: going online, accepting an
offer and finishing a trip stay buttons in the rider app.
"""

from typing import Annotated, Literal

from agents import RunContextWrapper, function_tool
from pydantic import Field

from app.modules.ai import rider_self
from app.modules.ai.context import AIContext
from app.modules.ai.tools.runner import run_tool
from app.modules.users.model import Role, User

RIDER = {Role.RIDER}


@function_tool
async def my_earnings(
    wrapper: RunContextWrapper[AIContext], period: Literal["today", "week", "month"] = "today"
) -> str:
    """Your deliveries and pay for today, the last 7 days ("week") or the last 30 ("month"):
    how many, the total, the average per delivery, the distance, a day-by-day list for a
    week or month, and how pay is worked out. Matches the app's home screen.

    Args:
        period: today, week (last 7 days) or month (last 30 days).
    """

    def work(db, user: User):
        return rider_self.earnings(db, user, period)

    return await run_tool(wrapper, "my_earnings", "Added up your pay", RIDER, work, {"period": period})


@function_tool
async def my_deliveries(wrapper: RunContextWrapper[AIContext], limit: Annotated[int, Field(ge=1, le=10)] = 5) -> str:
    """Your most recent finished deliveries, newest first: restaurant, when, distance and pay.

    Args:
        limit: How many (1-10).
    """

    def work(db, user: User):
        return rider_self.deliveries(db, user, limit)

    return await run_tool(wrapper, "my_deliveries", "Looked up your recent deliveries", RIDER, work, {"limit": limit})


@function_tool
async def current_trip(wrapper: RunContextWrapper[AIContext]) -> str:
    """The trip in your hands right now, stop by stop, with the next step (where to pick up
    or deliver, and by when), plus any offer waiting for your answer."""

    def work(db, user: User):
        return rider_self.trip(db, user)

    return await run_tool(wrapper, "current_trip", "Checked your current trip", RIDER, work)


@function_tool
async def my_status(wrapper: RunContextWrapper[AIContext]) -> str:
    """Your account: online or not, account status, rating, vehicle, bag size, and how long
    ago the app last reported your location."""

    def work(db, user: User):
        return rider_self.status(db, user)

    return await run_tool(wrapper, "my_status", "Checked your account", RIDER, work)


@function_tool
async def why_no_offers(wrapper: RunContextWrapper[AIContext]) -> str:
    """Why offers might not be coming: the same checks dispatch makes before offering a
    trip (account active, online, app reporting location, no trip in hand), in order, then
    whether packed food is waiting within your pickup radius. Each check says what to do."""

    def work(db, user: User):
        return rider_self.why_no_offers(db, user)

    return await run_tool(wrapper, "why_no_offers", "Checked why offers aren't coming", RIDER, work)


RIDER_HELP_TOOLS = [my_earnings, my_deliveries, current_trip, my_status, why_no_offers]
