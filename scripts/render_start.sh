#!/bin/sh
# Start QuickServe's backend on Render's free plan: ONE container for the API,
# the worker and the notifier.
#
# Why one container? On Render, background workers have no free plan; only
# web services do. So this script starts the worker (order timeouts + the
# dispatcher) and the notifier (outbox -> notifications) in the background
# and runs the API in the foreground. On a paid plan they'd be separate
# services, as in docker-compose.yml and Kubernetes. Both loops are safe to run
# beside each other and beside a second copy (SKIP LOCKED, advisory locks).
#
# The trade-off: if a background loop died, nothing would restart it until the
# next deploy or restart. Both loops already catch their own errors and retry.
set -eu

# /health reports which commit is running. Render sets RENDER_GIT_COMMIT.
if [ -n "${RENDER_GIT_COMMIT:-}" ]; then
  GIT_SHA=$(printf '%s' "$RENDER_GIT_COMMIT" | cut -c1-7)
  export GIT_SHA
fi

# 0. Our own database on a shared server (see scripts/ensure_database.py).
python -m scripts.ensure_database

# 1. Bring the database schema up to date. Safe to run on every start: Alembic
#    does nothing when it's already at the newest migration.
alembic upgrade head

# 2. The demo restaurants and accounts. The seed skips what already exists, so
#    this is a no-op after the first start. It refuses to run without the
#    SEED_*_PASSWORD variables, because the demo passwords in Git are public.
if [ "${SEED_ON_START:-false}" = "true" ]; then
  python -m scripts.seed || echo "seed failed; the API starts anyway" >&2
fi

# 3. The background loops.
python -m app.worker &
python -m app.notifier &

# 4. The API, in the foreground. Render routes traffic to $PORT.
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
