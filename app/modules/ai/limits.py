"""Per-person and whole-platform limits on AI messages (Redis counters).

Free LLM tiers are small and shared by everyone on the site, and a paid key
costs money per message. Two counters protect both:

- per person per hour (AI_MESSAGES_PER_HOUR): one busy user can't use up the
  day for everyone;
- whole platform per day (AI_DAILY_MESSAGE_LIMIT): a hard ceiling on the bill.

Like the login limits, they fail open if Redis is down: the provider's own
limits still apply, and an outage shouldn't switch the assistant off.
"""

import logging
import uuid
from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.exceptions import TooManyRequests
from app.core.logging import log_event
from app.core.redis import RedisError, get_redis

log = logging.getLogger("quickserve.ai")


def check_and_count(user_id: uuid.UUID) -> None:
    s = get_settings()
    now = datetime.now(UTC)
    user_key = f"ai:msgs:user:{user_id}:{now:%Y%m%d%H}"
    day_key = f"ai:msgs:day:{now:%Y%m%d}"
    try:
        r = get_redis()
        with r.pipeline() as p:
            p.incr(user_key)
            p.expire(user_key, 3600)
            p.incr(day_key)
            p.expire(day_key, 86400)
            user_count, _, day_count, _ = p.execute()
    except RedisError as exc:
        log_event(log, logging.WARNING, "ai limits unavailable (redis down), allowing", error=str(exc))
        return
    if day_count > s.ai_daily_message_limit:
        raise TooManyRequests("The assistant has reached today's limit. It will be back tomorrow.", retry_after=3600)
    if user_count > s.ai_messages_per_hour:
        seconds_left = 3600 - (now.minute * 60 + now.second)
        raise TooManyRequests(
            "You've sent a lot of messages this hour. Try again a bit later.", retry_after=seconds_left
        )
