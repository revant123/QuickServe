"""The free-hosting setup: Render runs the backend, Vercel serves the frontend.

These check the configuration files against each other and against the code,
so a rename in one place can't silently break the deploy. The Terraform that
manages both (infra/terraform) has its own tests too (`terraform test`, in
CI's terraform job); these are the checks that need the Python side."""

import json
import os
import re
from pathlib import Path

import psycopg
import pytest

from app.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]
TERRAFORM = ROOT / "infra" / "terraform"
RENDER_TF = (TERRAFORM / "render.tf").read_text()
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


def _setting(name: str) -> str:
    """A string attribute of the Render service in render.tf (name = "value")."""
    match = re.search(rf'^\s*{name}\s*=\s*"([^"]*)"', RENDER_TF, re.MULTILINE)
    assert match, f"{name} not found in infra/terraform/render.tf"
    return match.group(1)


def _api_settings() -> dict[str, str]:
    """The environment variables Terraform owns: the api_settings map in render.tf."""
    block = re.search(r"api_settings = \{(.*?)\n  \}", RENDER_TF, re.DOTALL).group(1)
    return dict(re.findall(r'^\s*([A-Z_]+)\s*=\s*"([^"]*)"', block, re.MULTILINE))


def _all_terraform() -> str:
    """Every .tf file of the stack, with # comments removed (they explain, they don't run)."""
    lines = (line.split("#", 1)[0] for f in sorted(TERRAFORM.rglob("*.tf")) for line in f.read_text().splitlines())
    return "\n".join(lines)


def test_render_runs_on_the_free_plan_near_india():
    assert (_setting("plan"), _setting("region")) == ("free", "singapore")
    # The free plan allows one free Postgres and one free Key Value per workspace,
    # and QuickKart has them: Terraform must never create, import or read them.
    code = _all_terraform()
    for kind in ("render_postgres", "render_redis", "render_key_value"):
        assert kind not in code, f"{kind} would touch QuickKart's datastores"
    assert "quickkart" not in code.lower()  # QuickKart is only ever mentioned in comments


def test_the_start_script_exists_and_runs_every_piece():
    script = ROOT / _setting("start_command").split()[-1]
    text = script.read_text()
    for step in (
        "alembic upgrade head",
        "python -m app.worker &",
        "python -m app.notifier &",
        "exec uvicorn app.main:app",
    ):
        assert step in text
    assert _setting("health_check_path") == "/health"
    assert _setting("auto_deploy_trigger") == "checksPass"  # only commits whose CI passed
    assert (ROOT / _setting("dockerfile_path")).is_file()


def test_render_gets_our_own_database_and_redis_number_and_no_secrets():
    env = _api_settings()
    assert env["DATABASE_NAME"] == "quickserve"  # our own database on QuickKart's server
    assert env["REDIS_DB"] == "1"  # QuickKart uses 0
    assert env["DEMO_FLEET"] == "true"  # the demo site's simulated riders
    assert env["ENVIRONMENT"] not in ("local", "test", "ci")  # so the seed refuses public passwords
    # Never in Git: these stay in the Render dashboard and Terraform keeps them.
    for key in (
        "DATABASE_URL",
        "REDIS_URL",
        "JWT_SECRET_KEY",
        "SEED_CUSTOMER_PASSWORD",
        "SEED_STAFF_PASSWORD",
        "AI_API_KEY",
    ):
        assert key not in env
    # Every setting Terraform owns is one the app actually reads.
    fields = {name.upper() for name in Settings.model_fields}
    assert set(env) - {"SEED_ON_START"} <= fields
    assert "SEED_ON_START" in (ROOT / "scripts" / "render_start.sh").read_text()  # read by the shell script


def test_every_live_resource_is_protected_from_deletion():
    code = _all_terraform()
    resources = re.findall(r'^resource "([a-z_]+)" "([a-z_]+)"', code, re.MULTILINE)
    assert len(resources) == 3
    assert code.count("prevent_destroy = true") == len(resources)
    imports = re.findall(r"^\s*to = ([a-z_]+\.[a-z_]+)", code, re.MULTILINE)
    assert sorted(imports) == sorted(f"{kind}.{name}" for kind, name in resources)  # adopted, not created


def test_vercel_forwards_the_api_to_the_render_service():
    # Render adds a few characters when the plain name is taken: quickserve-api-h4n9.
    api_url = "https://quickserve-api-h4n9.onrender.com"
    assert api_url.startswith(f"https://{_setting('name')}")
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
    # One difference, on purpose: Vercel lets the page knock on Render directly
    # to wake the free API (frontend/src/api/wake.ts). nginx serves the API on
    # the same origin, so it doesn't need that.
    api_origin = _render_origin()
    assert headers["Content-Security-Policy"].replace(f" {api_origin}", "") == csp_in_nginx
    assert f"connect-src 'self' {api_origin};" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"


def _render_origin() -> str:
    """The Render API's origin, read from the /api rewrite."""
    api = next(r for r in VERCEL["rewrites"] if r["source"] == "/api/:path*")
    return re.match(r"https://[^/]+", api["destination"]).group(0)


def test_the_page_wakes_the_same_render_service_it_proxies_to():
    build = VERCEL["buildCommand"]
    wake = re.search(r"VITE_WAKE_URL=(\S+)", build).group(1)
    assert wake == _render_origin() + "/health"
    assert build.endswith("npm run build && node scripts/check-size.mjs")
