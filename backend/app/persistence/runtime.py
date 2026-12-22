"""Checks for long-lived processes that run separately from the migration job."""
from __future__ import annotations

import os

import psycopg
from psycopg.conninfo import conninfo_to_dict


def production_mode() -> bool:
    mode = os.environ.get("CLAIMSENSE_ENV", "development")
    if mode not in {"development", "production"}:
        raise RuntimeError("CLAIMSENSE_ENV must be development or production")
    return mode == "production"


def verify_runtime_dsn(dsn: str, expected_group: str) -> None:
    if not dsn or conninfo_to_dict(dsn).get("sslmode") != "verify-full":
        raise RuntimeError("Production PostgreSQL DSNs require sslmode=verify-full")
    with psycopg.connect(dsn, connect_timeout=5) as db:
        row = db.execute(
            """SELECT pg_has_role(current_user, %s, 'USAGE'),
                      rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
               FROM pg_roles WHERE rolname=current_user""",
            (expected_group,),
        ).fetchone()
        if row != (True, False):
            raise RuntimeError(f"Production PostgreSQL login must use {expected_group} without elevated privileges")
