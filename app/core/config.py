"""Application settings.

Every value that changes between environments (local, CI, staging, prod) or that
the business changes over time (fees, tax rates, timeouts) lives here, read
from environment variables or a .env file. Nothing like this is hard-coded in
business logic.

Why? Twelve-factor config: the same Docker image runs everywhere, and only the
environment differs. It is also a FinOps habit: a fee or timeout you can change
without a redeploy is cheaper to operate.
"""

from decimal import Decimal
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-only-insecure-secret-change-me-before-deploying"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "QuickServe API"
    environment: str = "local"
    # The Git commit the image was built from (Phase 16). The Dockerfile sets it
    # from a build argument; a local run says "unknown".
    git_sha: str = "unknown"

    # postgresql+psycopg:// selects the psycopg 3 driver. A bare postgresql://
    # URL would make SQLAlchemy look for the older psycopg2 driver.
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5434/quickserve"

    # Print every SQL statement SQLAlchemy sends. Turn this on while learning.
    sql_echo: bool = False

    # One log line per SQL statement, without its values (app/core/query_log.py):
    # all, slow (200 ms or more, plus failures) or off.
    query_log: Literal["all", "slow", "off"] = "off"

    # --- Login tokens (JWT) ---
    # Anyone who knows this secret can create valid tokens for ANY user, so in a
    # real deployment it comes from a secrets manager, never from Git.
    # Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"
    jwt_secret_key: str = DEV_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30

    # --- Redis (Phase 4): cache, login rate limits, logged-out tokens ---
    # Host port 6380, not the default 6379, so it can't collide with another
    # project's Redis on the same machine (same idea as PostgreSQL on 5434).
    redis_url: str = "redis://localhost:6380/0"
    # If Redis is slow or down, give up quickly instead of making every request
    # wait. Every Redis feature here degrades gracefully without it.
    redis_timeout_seconds: float = 0.5

    # Customer menu cache. Short on purpose: stock badges ("Only 3 left") may be
    # this many seconds old. Ordering is never affected, because the order itself
    # always checks stock in PostgreSQL.
    menu_cache_ttl_seconds: int = 10

    # Failed logins allowed per window before answering 429 Too Many Requests.
    login_max_failures_per_email: int = 5
    login_max_failures_per_ip: int = 20
    login_failure_window_seconds: int = 900

    # Background worker: how often to run the order timeout job and (Phase 18)
    # the dispatcher. 15 s: offers expire and batches finalize within 15 s of
    # their deadline (30 s before Phase 18, when only timeouts ran).
    worker_interval_seconds: int = 15

    # Prometheus metrics, served on their OWN port, never on the public API port.
    # 0 turns the metrics server off (tests do this). The API and the worker need
    # different ports when they run on the same machine.
    metrics_port: int = 9100
    # Tracing (Phase 15). Off by default (tests, a bare `uvicorn` run); Compose
    # and Kubernetes turn it on. Where spans go and how many requests are traced
    # come from the standard OTEL_* environment variables (see app/core/tracing.py).
    tracing_enabled: bool = False
    # A request that runs the same SQL statement this many times is flagged as a
    # suspected N+1 (a log line, a metric and a span attribute).
    n_plus_one_threshold: int = 10
    worker_metrics_port: int = 9101
    notifier_metrics_port: int = 9102

    # Notifier (Phase 8): delivers outbox events as notifications.
    notifier_interval_seconds: float = 2.0  # how often to look for new events when idle
    notifier_batch_size: int = 100
    notifier_max_attempts: int = 5  # then the event is dead-lettered for a human to look at
    outbox_retention_days: int = 7  # delivered events are deleted after this

    # Behind a proxy (Phase 9): addresses of OUR reverse proxy (the gateway),
    # comma-separated, as IPs or networks. Only requests coming from these may
    # tell us the client's address in X-Forwarded-For. Empty = no proxy: the
    # TCP peer is the client. See app/core/client_ip.py.
    trusted_proxy_cidrs: str = ""

    # Logging: JSON lines (for log tools) or plain text (easier to read while coding).
    log_level: str = "INFO"
    log_json: bool = True

    # Connection pool. See README: "What is connection pooling and why does it cost money?"
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout_seconds: int = 30

    # --- Real-world order rules (see README: "Business rules borrowed from Zomato and Swiggy") ---
    # A restaurant must accept a paid order within this window, or it is auto-rejected.
    restaurant_accept_timeout_seconds: int = 240

    # Phase 14: riders and restaurant payouts. Illustrative numbers, not any
    # platform's real rates.
    # A rider's pay for one order: a base amount plus a per-km amount for the
    # restaurant-to-customer distance, rounded to whole rupees.
    rider_base_pay: Decimal = Decimal("20")
    rider_pay_per_km: Decimal = Decimal("6")
    # Wrong delivery codes allowed before the order is locked for support.
    # 5 tries at a 4-digit code: a 0.05% chance of guessing it.
    delivery_code_max_attempts: int = 5
    # The platform's commission on the restaurant's food sales, and the GST the
    # restaurant pays on that commission (a service). Reported Indian commission
    # rates range from about 16% to 30%.
    restaurant_commission_percent: Decimal = Decimal("20")
    gst_on_commission_percent: Decimal = Decimal("18")
    # An order that is never paid releases its reserved stock after this window.
    unpaid_order_timeout_seconds: int = 600
    # A payment can still land after that (a slow UPI approval). Up to this long
    # after the deadline we try to reserve the stock again and keep the order;
    # later than this, or if something is gone, the money is returned.
    late_payment_grace_seconds: int = 900
    # A rider whose app hasn't sent a heartbeat for this long gets no offers, and
    # an offer they haven't answered moves on (app/modules/delivery/presence.py).
    rider_presence_ttl_seconds: int = 30

    # --- Pricing (Phase 11). See app/modules/pricing/calculator.py and the README. ---
    # Illustrative values modelled on Zomato/Swiggy in 2026. Real platforms tune
    # them per city and per week, which is why they're settings, not constants.
    # The timezone the surge windows below are written in.
    pricing_timezone: str = "Asia/Kolkata"
    # Flat, every order, before GST (Zomato's was Rs 14.90 from March 2026).
    platform_fee: Decimal = Decimal("14.90")
    # Delivery fee by ROAD distance, as (up to km, fee) slabs. Beyond the last
    # slab nobody delivers, whatever the restaurant's own radius says.
    delivery_fee_slabs: list[tuple[Decimal, Decimal]] = [
        (Decimal("2"), Decimal("20.00")),
        (Decimal("4"), Decimal("30.00")),
        (Decimal("6"), Decimal("45.00")),
        (Decimal("8"), Decimal("60.00")),
    ]
    # Free delivery for bigger orders, but only nearby: a long ride costs the
    # platform the same whatever the order is worth.
    free_delivery_above: Decimal = Decimal("299.00")
    free_delivery_max_km: Decimal = Decimal("4")
    # Straight-line distance x this = estimated road distance (a "detour index").
    road_detour_factor: Decimal = Decimal("1.25")
    # Small orders cost the platform as much to deliver as big ones.
    small_order_below: Decimal = Decimal("149.00")
    small_order_fee: Decimal = Decimal("15.00")
    # Surge: time windows in pricing_timezone, "HH:MM-HH:MM" (may cross midnight).
    peak_hours: list[str] = ["19:00-22:00"]
    peak_fee: Decimal = Decimal("10.00")
    late_night_hours: list[str] = ["23:00-05:00"]
    late_night_fee: Decimal = Decimal("15.00")
    # Charged while an admin has switched "rain mode" on (it switches itself off).
    rain_fee: Decimal = Decimal("25.00")
    # GST, applied by the platform as the e-commerce operator (Section 9(5)).
    gst_rate_food: Decimal = Decimal("0.05")  # restaurant food and packaging
    gst_rate_fees: Decimal = Decimal("0.18")  # the platform's own services: delivery, platform, small-order, surge

    # --- Discovery (Phase 12): near me, ETA, ratings, search. See the README. ---
    # ETA, the way Swiggy's engineering blog breaks it down:
    #   max(find a rider + ride to the restaurant, cooking) + ride to you (+ handing over)
    rider_first_mile_minutes: int = 8
    rider_speed_kmph: Decimal = Decimal("20")  # average city speed, signals included
    handoff_minutes: int = 4  # parking, finding the door, handing over
    # Phase 18: how long a restaurant's slot list (AVAILABLE / NOT AVAILABLE) is
    # cached. Events (a new order, a rider going offline...) clear it sooner.
    slot_cache_ttl_seconds: int = 30
    # A simulated rider fleet for a demo site (app/modules/delivery/demo_fleet.py):
    # riders near every restaurant who stay online, accept offers and deliver.
    # Never on for real riders; infra/terraform/render.tf turns it on for the live demo.
    demo_fleet: bool = False
    # Rider locations (live tracking) are deleted after this many days. Alerts
    # keep the single point where they were noticed, for as long as the alert.
    location_retention_days: int = 30
    # Ratings. Fewer reviews than this shows "New" instead of an average.
    rating_min_count: int = 3
    # Ranking by rating uses a Bayesian average: every restaurant starts with this
    # many imaginary reviews at the platform's average, so 1 five-star review
    # can't beat 400 reviews averaging 4.6. Used until the platform has ratings.
    rating_prior_weight: int = 10
    rating_prior_mean: Decimal = Decimal("4.0")
    # Customers can review an order for this many days after delivery.
    review_window_days: int = 7
    # Typo tolerance: how similar (0-1, pg_trgm word_similarity) a dish name must
    # be when the exact search found nothing. "paner" vs "Kadhai Paneer" is 0.67.
    search_fuzzy_threshold: float = 0.4

    # --- Agentic AI (app/modules/ai) ---
    # Any provider with an OpenAI-compatible Chat Completions API works, chosen
    # by these three settings alone (no code change):
    #   Gemini (free tier): AI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
    #   Groq (free tier):   AI_BASE_URL=https://api.groq.com/openai/v1
    #   OpenAI:             leave AI_BASE_URL empty
    # AI_MODEL is the provider's model id, e.g. a current "flash" model from
    # Google AI Studio. With no key or no model, the AI endpoints answer
    # "AI isn't set up yet" and the rest of QuickServe is unaffected.
    ai_api_key: SecretStr | None = None
    ai_base_url: str | None = None
    ai_model: str | None = None
    # Model turns per message (each tool call costs a turn): a runaway loop stops here.
    ai_max_turns: int = 8
    # One whole chat reply, model calls and tools included.
    ai_request_timeout_seconds: float = 60
    # One tool call (a database read). Tools are quick; a slow one means trouble.
    ai_tool_timeout_seconds: float = 10
    # Free tiers are small and shared by everyone using the site: per person per
    # hour, and for the whole platform per day (Redis counters).
    ai_messages_per_hour: int = 30
    ai_daily_message_limit: int = 500
    ai_max_message_chars: int = 1000
    # How much earlier conversation is sent with each message (SDK items).
    ai_history_items: int = 40
    # Conversations are deleted after this many days (the worker does it).
    ai_conversation_retention_days: int = 30
    # Price per million tokens, for the cost metric. 0 on a free tier.
    ai_price_input_per_million_usd: Decimal = Decimal("0")
    ai_price_output_per_million_usd: Decimal = Decimal("0")
    # Phase 7: with no key, AI_OFFLINE_DEMO=true runs the assistants on a
    # rule-based stand-in (app/modules/ai/offline.py) over the real tools, for a
    # demo without a key or internet. Every answer says "Offline demo". A key wins.
    ai_offline_demo: bool = False
    # The SDK's own tracing exports to OpenAI and needs an OpenAI key; off by
    # default. QuickServe records every run and tool call itself (ai_runs).
    ai_sdk_tracing: bool = False
    # Review labelling (phase 4): the worker sends new reviews to the model in
    # batches, at most this many batches a day, at most one every few minutes.
    # A free tier allows few requests a day; reviews wait for the next batch,
    # and without AI (or past the budget) a keyword labeller fills in.
    ai_label_batch_size: int = 20
    ai_label_batches_per_day: int = 6
    ai_label_interval_minutes: int = 30
    # Tell a store's managers when one complaint recurs: this many negative
    # reviews in this many days, at most once per window per complaint.
    review_issue_threshold: int = 3
    review_issue_window_days: int = 7

    @property
    def ai_configured(self) -> bool:
        return bool(self.ai_api_key and self.ai_api_key.get_secret_value() and self.ai_model)

    @property
    def ai_offline(self) -> bool:
        """The offline demo runs only when asked for and no real model is set up."""
        return self.ai_offline_demo and not self.ai_configured

    # Render's free plan allows ONE free Postgres and ONE free Key Value per
    # workspace. To share them with another app, QuickServe can use its own
    # database on the same Postgres server and its own Redis database number:
    # these replace the name / number in DATABASE_URL and REDIS_URL.
    database_name: str | None = None
    redis_db: int | None = None

    @field_validator("database_url")
    @classmethod
    def use_psycopg3_driver(cls, url: str) -> str:
        """Hosts hand out URLs like postgres://... (Render, Heroku) or postgresql://...
        Both mean "PostgreSQL, default driver", which SQLAlchemy reads as psycopg2,
        not installed here. Rewrite the scheme so any host's URL works as given."""
        for scheme in ("postgres://", "postgresql://"):
            if url.startswith(scheme):
                return "postgresql+psycopg://" + url[len(scheme) :]
        return url

    @model_validator(mode="after")
    def use_own_database_and_redis_db(self):
        if self.database_name:
            self.database_url = _with_path(self.database_url, self.database_name)
        if self.redis_db is not None:
            self.redis_url = _with_path(self.redis_url, str(self.redis_db))
        return self

    @model_validator(mode="after")
    def refuse_dev_secret_outside_local(self):
        # Fail at startup, loudly, instead of running in production with a
        # secret that is published on GitHub.
        if self.environment not in ("local", "test", "ci") and self.jwt_secret_key == DEV_JWT_SECRET:
            raise ValueError("JWT_SECRET_KEY must be set to a real secret outside local development")
        if len(self.jwt_secret_key) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters")
        return self


def _with_path(url: str, path: str) -> str:
    """The same URL (user, password, host, query) with a different /path."""
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + path))


@lru_cache
def get_settings() -> Settings:
    return Settings()
