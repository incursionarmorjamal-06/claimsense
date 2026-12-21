"""Apply the ClaimSense PostgreSQL schema."""
import os
from pathlib import Path

import psycopg


def migrate() -> None:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(45217001)")
        conn.execute(Path(__file__).with_name("001_runtime.sql").read_text(encoding="utf-8"))


if __name__ == "__main__":
    migrate()
