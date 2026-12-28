"""The SQL query log: what it prints, what it must never print, and when it stays quiet."""

import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from app.core.query_log import current_request, install_query_log
from app.database.session import engine as app_engine
from tests.conftest import TEST_PASSWORD


@pytest.fixture
def make_engine(caplog):
    caplog.set_level(logging.INFO, logger="quickserve.sql")
    engines = []

    def _make(mode):
        engines.append(create_engine(app_engine.url))
        install_query_log(engines[-1], mode)
        return engines[-1]

    yield _make
    for e in engines:
        e.dispose()


@pytest.fixture
def in_request():
    token = current_request.set("GET /things")
    yield
    current_request.reset(token)


def _lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "quickserve.sql"]


def test_logs_time_rows_request_and_sql_but_no_values(make_engine, in_request, caplog):
    with make_engine("all").connect() as conn:
        caplog.clear()  # the first connection asks PostgreSQL for its version
        conn.execute(text("SELECT CAST(:email AS text)\n   AS email"), {"email": "secret@example.com"})
    (line,) = _lines(caplog)
    assert line.startswith("[query] ") and " ms | 1 rows | GET /things | SELECT CAST(%(email)s" in line
    assert "secret" not in line and "\n" not in line


def test_a_failure_logs_the_error_code_not_the_value(make_engine, caplog):
    with make_engine("slow").connect() as conn, pytest.raises(DBAPIError, match="secret"):
        conn.execute(text("SELECT CAST(:n AS integer)"), {"n": "secret"})
    (line,) = _lines(caplog)
    assert "| FAILED 22P02 | background | SELECT CAST" in line
    assert "secret" not in line


def test_background_work_is_silent_unless_slow(make_engine, caplog):
    with make_engine("all").connect() as conn:
        conn.execute(text("SELECT 1"))
        assert _lines(caplog) == []
        conn.execute(text("SELECT pg_sleep(0.21)"))
    assert len(_lines(caplog)) == 1


def test_slow_mode_skips_fast_statements_in_a_request(make_engine, in_request, caplog):
    with make_engine("slow").connect() as conn:
        conn.execute(text("SELECT 1"))
        conn.execute(text("SELECT pg_sleep(0.21)"))
    (line,) = _lines(caplog)
    assert "| GET /things | SELECT pg_sleep" in line


def test_two_threads_overlapping_on_one_connection_both_get_their_answer(make_engine, caplog):
    with make_engine("all").connect() as conn, ThreadPoolExecutor(2) as pool:
        caplog.clear()
        done = pool.map(lambda _: conn.execute(text("SELECT pg_sleep(0.21)")).rowcount, range(2))
        assert list(done) == [1, 1]
    assert len(_lines(caplog)) == 2


def test_real_requests_are_named_and_health_checks_are_not_logged(client, customer, monkeypatch, caplog):
    """Through the real app: the endpoint runs in a worker thread and must still know its request."""
    import app.database.session as session
    import app.main as main

    engine = create_engine(app_engine.url)
    install_query_log(engine, "all")
    monkeypatch.setattr(main, "engine", engine)
    session.SessionLocal.configure(bind=engine)
    caplog.set_level(logging.INFO)
    try:
        assert client.get("/health/ready").status_code == 200
        assert _lines(caplog) == []
        r = client.post("/api/v1/auth/login", data={"username": customer.email, "password": TEST_PASSWORD})
        assert r.status_code == 200
    finally:
        session.SessionLocal.configure(bind=app_engine)
        engine.dispose()
    lines = _lines(caplog)
    assert any("FROM users" in line for line in lines)
    assert all("| POST /api/v1/auth/login |" in line for line in lines)
    assert customer.email not in "".join(lines) and customer.password_hash not in "".join(lines)
