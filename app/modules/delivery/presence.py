"""Is this rider's app open right now? A Redis heartbeat.

    rider:online:<rider id> = 1, expiring after RIDER_PRESENCE_TTL_SECONDS (30)

The rider app beats every 10 seconds while the rider is online, and every beat
sets the key again. If the phone dies, loses signal or the app is closed, nobody
has to notice: the key expires on its own, and the dispatcher

  - stops offering that rider new trips, and
  - takes back an offer they haven't answered, so it goes to the next rider.

Why Redis and not rider_profiles.last_seen_at? It's one tiny write every 10
seconds per rider, it's worthless a minute later, and "delete it after 30
seconds" is exactly what a TTL does. last_seen_at (PostgreSQL, 20 minutes) stays
the slower rule for planning delivery slots, where a rider in a lift for a
minute shouldn't make every slot disappear.

If Redis is down, silent() reports nobody, so dispatch falls back to the
last_seen_at rule instead of stopping.
"""

import logging
import uuid
from collections.abc import Iterable

from app.core.config import get_settings
from app.core.redis import RedisError, get_redis

log = logging.getLogger("quickserve.presence")


def _key(rider_id: uuid.UUID) -> str:
    return f"rider:online:{rider_id}"


def beat(rider_id: uuid.UUID) -> None:
    try:
        get_redis().set(_key(rider_id), 1, ex=get_settings().rider_presence_ttl_seconds)
    except RedisError:
        log.warning("could not store a rider heartbeat (Redis down)")


def clear(rider_id: uuid.UUID) -> None:
    """The rider went offline on purpose: don't wait for the key to expire."""
    try:
        get_redis().delete(_key(rider_id))
    except RedisError:
        log.warning("could not clear a rider heartbeat (Redis down); it expires on its own")


def silent(rider_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Which of these riders have no live heartbeat. One MGET, however many riders."""
    ids = list(rider_ids)
    if not ids:
        return set()
    try:
        values = get_redis().mget([_key(i) for i in ids])
    except RedisError:
        log.warning("could not read rider heartbeats (Redis down); using last_seen_at only")
        return set()
    return {i for i, v in zip(ids, values, strict=True) if v is None}
