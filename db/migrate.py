"""Apply the ClaimSense PostgreSQL schema."""
import hashlib
import os
import re
from pathlib import Path

import psycopg
from psycopg import sql

MIGRATION_DIR = Path(__file__).parent
MIGRATION_LOCK_ID = 45217001
MIGRATION_NAME = re.compile(r"(?P<version>[0-9]{3})_[a-z0-9_]+\.sql$")


class MigrationDriftError(RuntimeError):
    """An applied migration no longer matches its recorded checksum."""


def _migrations() -> list[tuple[int, Path]]:
    migrations = []
    seen_versions = set()
    for path in sorted(MIGRATION_DIR.glob("*.sql")):
        match = MIGRATION_NAME.fullmatch(path.name)
        if match is None:
            continue
        version = int(match.group("version"))
        if version in seen_versions:
            raise RuntimeError(f"duplicate database migration version: {version}")
        seen_versions.add(version)
        migrations.append((version, path))
    return migrations


def _provision_runtime_logins(conn: psycopg.Connection) -> None:
    api_user = os.environ.get("API_DB_USER")
    api_password = os.environ.get("API_DB_PASSWORD")
    evidence_user = os.environ.get("EVIDENCE_DB_USER")
    evidence_password = os.environ.get("EVIDENCE_DB_PASSWORD")
    decision_user = os.environ.get("DECISION_DB_USER")
    decision_password = os.environ.get("DECISION_DB_PASSWORD")
    configured = (
        api_user,
        api_password,
        evidence_user,
        evidence_password,
        decision_user,
        decision_password,
    )
    if not any(configured):
        return
    if not all(value is not None and value.strip() for value in configured):
        raise RuntimeError(
            "API_DB_USER, API_DB_PASSWORD, EVIDENCE_DB_USER, "
            "EVIDENCE_DB_PASSWORD, DECISION_DB_USER, and DECISION_DB_PASSWORD "
            "must be configured together"
        )
    assert api_user is not None and api_password is not None
    assert evidence_user is not None and evidence_password is not None
    assert decision_user is not None and decision_password is not None
    runtime_users = {api_user, evidence_user, decision_user}
    if len(runtime_users) != 3:
        raise RuntimeError(
            "API_DB_USER, EVIDENCE_DB_USER, and DECISION_DB_USER must be different"
        )
    if runtime_users & {
        "claimsense_api_runtime",
        "claimsense_evidence_runtime",
        "claimsense_decision_runtime",
    }:
        raise RuntimeError("runtime login names must not reuse a privilege-group role")

    for username, password, group in (
        (api_user, api_password, "claimsense_api_runtime"),
        (evidence_user, evidence_password, "claimsense_evidence_runtime"),
        (decision_user, decision_password, "claimsense_decision_runtime"),
    ):
        role = sql.Identifier(username)
        literal = sql.Literal(password)
        exists = conn.execute(
            """SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication,
                      rolbypassrls
               FROM pg_roles WHERE rolname = %s""",
            (username,),
        ).fetchone()
        if exists is None:
            conn.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION PASSWORD {}"
                ).format(role, literal)
            )
        else:
            if any(exists):
                raise RuntimeError(
                    f"runtime login {username!r} already has elevated database privileges"
                )
            conn.execute(
                sql.SQL("ALTER ROLE {} LOGIN INHERIT PASSWORD {}").format(
                    role, literal
                )
            )
        conn.execute(
            sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), role)
        )


def verify_applied(dsn: str) -> None:
    """Validate the deployed schema using a read-only migration journal check."""
    expected = [
        (version, path.name, hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest())
        for version, path in _migrations()
    ]
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        installed = conn.execute(
            "SELECT version, filename, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
    if installed != expected:
        raise MigrationDriftError("Applied migrations do not match the running release")


def migrate() -> None:
    migration_dsn = os.environ.get("MIGRATION_DATABASE_URL") or os.environ["DATABASE_URL"]
    with psycopg.connect(migration_dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                   version integer PRIMARY KEY,
                   filename text NOT NULL UNIQUE,
                   checksum text NOT NULL CHECK (length(checksum) = 64),
                   applied_at timestamptz NOT NULL DEFAULT now()
               )"""
        )
        for version, path in _migrations():
            sql = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            applied = conn.execute(
                "SELECT filename, checksum FROM schema_migrations WHERE version = %s",
                (version,),
            ).fetchone()
            if applied is not None:
                if applied != (path.name, checksum):
                    raise MigrationDriftError(
                        f"migration {version} differs from its recorded definition"
                    )
                continue
            conn.execute(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, filename, checksum) "
                "VALUES (%s, %s, %s)",
                (version, path.name, checksum),
            )
        _provision_runtime_logins(conn)


if __name__ == "__main__":
    migrate()
