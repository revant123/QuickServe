"""Create QuickServe's own database on a shared PostgreSQL server, if missing.

    DATABASE_URL=postgres://user:pw@host/other_app_db DATABASE_NAME=quickserve \\
        python -m scripts.ensure_database

On Render's free plan a workspace gets one free PostgreSQL server, already used
by another app. Its user may create databases, so QuickServe gets its own one
beside it: separate tables, separate migrations, nothing shared but the server.
Connects to the database named in DATABASE_URL (which exists) to do it.
Safe to run on every start: it does nothing when the database is there.
"""

import os
import re
import sys

import psycopg


def main() -> None:
    name = os.environ.get("DATABASE_NAME", "")
    if not name:
        return  # using DATABASE_URL's own database: nothing to create
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
        sys.exit(f"DATABASE_NAME must be a plain lowercase name, got {name!r}")
    url = re.sub(r"^postgres(ql)?(\+psycopg)?://", "postgresql://", os.environ["DATABASE_URL"])
    # CREATE DATABASE can't run inside a transaction block.
    with psycopg.connect(url, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists:
            return
        conn.execute(f'CREATE DATABASE "{name}"')  # name checked above: no injection
        print(f"Created database {name}")


if __name__ == "__main__":
    main()
