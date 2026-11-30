"""The free-hosting setup: Render runs the backend, Vercel serves the frontend.

These check the configuration files against each other and against the code,
so a rename in one place can't silently break the deploy."""

import json
import os
import re
from pathlib import Path

import psycopg
import pytest
import yaml

from app.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]
BLUEPRINT = yaml.safe_load((ROOT / "render.yaml").read_text())
VERCEL = json.loads((ROOT / "frontend" / "vercel.json").read_text())
SECRET = "x" * 40


@pytest.mark.parametrize(
    "given",
    [
        "postgres://u:p@dpg-abc.singapore-postgres.render.com/quickserve",  # Render, Heroku
        "postgresql://u:p@dpg-abc.singapore-postgres.render.com/quickserve",
        "postgresql+psycopg://u:p@dpg-abc.singapore-postgres.render.com/quickserve",
    ],
)
def test_any_hosts_database_url_uses_the_installed_driver(given):
    url = Settings(database_url=given, jwt_secret_key=SECRET).database_url
    assert url == "postgresql+psycopg://u:p@dpg-abc.singapore-postgres.render.com/quickserve"


def test_sharing_a_server_uses_our_own_database_and_redis_number():
    s = Settings(
        database_url="postgres://u:p@dpg-x-a/quickkart_db_7l02?sslmode=require",
        database_name="quickserve",
        redis_url="redis://red-x:6379",
        redis_db=1,
        jwt_secret_key=SECRET,
    )
    assert s.database_url == "postgresql+psycopg://u:p@dpg-x-a/quickserve?sslmode=require"
    assert s.redis_url == "redis://red-x:6379/1"
    plain = Settings(database_url="postgres://u:p@h/db", jwt_secret_key=SECRET)
    assert plain.database_url.endswith("@h/db")  # nothing set: nothing changed


def test_the_start_script_creates_our_database_once(monkeypatch, capsys):
    from scripts import ensure_database

    base = os.environ.get("DATABASE_URL", Settings().database_url)
    monkeypatch.setenv("DATABASE_URL", base)
    monkeypatch.setenv("DATABASE_NAME", "quickserve_ensure_test")
    admin = re.sub(r"^postgresql\+psycopg://", "postgresql://", base)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS quickserve_ensure_test")
    ensure_database.main()
    ensure_database.main()  # second start: already there, nothing printed
    assert capsys.readouterr().out.count("Created database quickserve_ensure_test") == 1
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute("DROP DATABASE quickserve_ensure_test")
    monkeypatch.setenv("DATABASE_NAME", "x; DROP DATABASE y")
    with pytest.raises(SystemExit):
        ensure_database.main()


def _api():
    return next(s for s in BLUEPRINT["services"] if s["type"] == "web")


def _env(service) -> dict:
    return {e["key"]: e for e in service["envVars"]}


def test_render_runs_on_the_free_plan_near_india():
    assert [(s["plan"], s["region"]) for s in BLUEPRINT["services"]] == [("free", "singapore")]
    # The free plan allows one free Postgres and one free Key Value per workspace,
    # and QuickKart has them: this Blueprint must not try to create more.
    assert "databases" not in BLUEPRINT
    assert all(s["type"] != "keyvalue" for s in BLUEPRINT["services"])


def test_the_start_script_exists_and_runs_every_piece():
    api = _api()
    script = ROOT / api["dockerCommand"].split()[-1]
    text = script.read_text()
    for step in (
        "alembic upgrade head",
        "python -m app.worker &",
        "python -m app.notifier &",
        "exec uvicorn app.main:app",
    ):
        assert step in text
    assert api["healthCheckPath"] == "/health"
    assert api["autoDeployTrigger"] == "checksPass"  # only commits whose CI passed


def test_render_wires_the_database_cache_and_secrets():
    api, env = _api(), _env(_api())
    assert env["DATABASE_URL"]["fromDatabase"]["name"] == "quickkart-db"
    assert env["DATABASE_NAME"]["value"] == "quickserve"  # our own database on that server
    assert env["REDIS_URL"]["fromService"] == {
        "type": "keyvalue",
        "name": "quickkart-redis",
        "property": "connectionString",
    }
    assert env["REDIS_DB"]["value"] == "1"  # QuickKart uses 0
    assert env["JWT_SECRET_KEY"] == {"key": "JWT_SECRET_KEY", "generateValue": True}
    # Never in Git: Render asks for them when the Blueprint is created.
    for key in ("SEED_CUSTOMER_PASSWORD", "SEED_STAFF_PASSWORD"):
        assert env[key]["sync"] is False and "value" not in env[key]
    assert env["DEMO_FLEET"]["value"] == "true"  # the demo site's simulated riders
    assert env["ENVIRONMENT"]["value"] not in ("local", "test", "ci")  # so the seed refuses public passwords
    assert api["name"] == "quickserve-api"


def test_vercel_forwards_the_api_to_the_render_service():
    # Render adds a few characters when the plain name is taken: quickserve-api-h4n9.
    api_url = "https://quickserve-api-h4n9.onrender.com"
    assert api_url.startswith(f"https://{_api()['name']}")
    targets = {r["source"]: r["destination"] for r in VERCEL["rewrites"]}
    assert targets["/api/:path*"] == f"{api_url}/api/:path*"
    assert targets["/health"] == f"{api_url}/health"


@pytest.mark.parametrize(
    ("path", "spa"),
    [
        ("/", True),
        ("/orders/123", True),
        ("/rider", True),
        ("/checkout", True),
        ("/api/v1/restaurants", False),
        ("/docs", False),
        ("/openapi.json", False),
        ("/health", False),
    ],
)
def test_screens_get_the_app_and_api_paths_dont(path, spa):
    fallback = VERCEL["rewrites"][-1]
    assert fallback["destination"] == "/index.html"
    pattern = "^" + fallback["source"].replace("/((?!", "/(?:(?!").rstrip(")") + ")$"
    assert bool(re.match(pattern, path)) is spa


def test_the_frontend_keeps_its_security_headers_on_vercel():
    nginx = (ROOT / "frontend" / "security-headers.conf").read_text()
    csp_in_nginx = re.search(r'Content-Security-Policy "([^"]+)"', nginx).group(1)
    headers = {h["key"]: h["value"] for h in VERCEL["headers"][0]["headers"]}
    assert headers["Content-Security-Policy"] == csp_in_nginx
    assert headers["X-Content-Type-Options"] == "nosniff"
