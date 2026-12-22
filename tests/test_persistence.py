import asyncio
import json
import os
import selectors
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import TypedDict

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from backend.app.persistence import (
    ActiveRunConflict,
    DatasetConflictError,
    DatasetImportError,
    IdempotencyConflict,
    RunLeaseConflict,
    RunStore,
    StaleRunLease,
    UnknownClaim,
    import_dataset,
)
from backend.app.persistence.checkpointer import postgres_checkpointer
from backend.app.persistence.recovery import recover_expired_runs
from db.migrate import migrate


@pytest.fixture
def postgres_url(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL persistence tests")
    schema = "test_" + uuid.uuid4().hex
    identifier = sql.Identifier(schema)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        try:
            isolated_url = make_conninfo(url, options=f"-c search_path={schema}")
            monkeypatch.setenv("DATABASE_URL", isolated_url)
            migrate()
            yield isolated_url
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


def _seed_claim(database_url, claim_id="C1", claim_version="v1"):
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """INSERT INTO claims (claim_id, claim_version, payload)
               VALUES (%s, %s, %s)""",
            (claim_id, claim_version, Jsonb({"status": "open"})),
        )


def test_claim_badges_follow_assessment_and_committed_outcome(postgres_url, monkeypatch):
    from backend.app.routes import triage

    claim = {
        "claim_id": "C1", "claim_version": "fingerprint", "product": "MOTOR",
        "claim_type": "flood", "claimed_amount": 1000, "incident_date": "2026-01-01",
        "reported_date": "2026-01-02", "status": "open",
    }

    async def read(tool, _args=None):
        if tool == "list_claims":
            return [claim]
        if tool == "get_claim":
            return claim
        assert tool == "get_policy"
        return {"policy_number": "P1"}

    async def reviewer(_request):
        return SimpleNamespace(role="admin")

    monkeypatch.setattr(triage._mcp_read, "call", read)
    monkeypatch.setattr(triage, "get_current_reviewer", reviewer)
    _seed_claim(postgres_url, claim_version=claim["claim_version"])

    async def exercise():
        version = await triage._claim_contract_version("C1", "fingerprint")
        async with await triage._journal() as db:
            await db.execute(
                "INSERT INTO triage_starts (claim_id, request_key, thread_id) VALUES ('C1', 'k', 't')"
            )

        async def check_status(expected):
            assert (await triage.list_claims(None))[0].status == expected
            assert (await triage.get_claim("C1", None)).status == expected

        await check_status("open")
        for assessment, badge in (
            ("info_requested", "needs_info"),
            ("awaiting_approval", "approval_required"),
            ("referred", "siu_required"),
            ("rejected", "rejected"),
        ):
            await triage._publish("t", "decision", {"status": assessment, "claim_version": version})
            await check_status(badge)
        claim["status"] = "approved"
        await check_status("approved")
        async with await triage._journal() as db:
            await db.execute(
                "INSERT INTO outcomes (action_id, claim_id, claim_version, payload) "
                "VALUES ('a1', 'C1', 'fingerprint', %s)",
                (Jsonb({"decision": "NOT_COVERED"}),),
            )
        await check_status("not_covered")
        async with await triage._journal() as db:
            await db.execute("UPDATE outcomes SET payload=%s", (Jsonb({"decision": "COVERED"}),))
            await db.execute(
                "INSERT INTO payout_outbox (action_id, amount, destination_ref) "
                "VALUES ('a1', 1000, 'simulated:a1')"
            )
        await check_status("payout_pending")
        for delivery, badge in (
            ("IN_FLIGHT", "payout_in_progress"), ("UNKNOWN", "payout_unconfirmed"),
            ("FAILED", "payout_failed"), ("SUCCEEDED", "payout_sent"),
        ):
            async with await triage._journal() as db:
                await db.execute("UPDATE payout_outbox SET delivery_state=%s", (delivery,))
            await check_status(badge)
        async with await triage._journal() as db:
            await db.execute("DELETE FROM payout_outbox")
            await db.execute("DELETE FROM outcomes")
        claim["status"] = "open"
        await triage._publish("t", "decision", {"status": "awaiting_approval", "claim_version": version})
        await triage._publish("t", "done", triage._halted_done_payload("C1", "t"))
        await check_status("open")
        await triage._publish("t", "decision", {"status": "info_requested", "claim_version": version})
        claim["claim_version"] = "new-fingerprint"
        await triage.get_claim("C1", None)
        await check_status("open")

    asyncio.run(exercise())


def _write_dataset(data_dir, statement="Water damaged my car."):
    policies = [
        {
            "policy_number": "P1",
            "customer_id": "CUSTOMER-1",
            "product": "MOTOR",
            "inception_date": "2025-01-01",
            "expiry_date": "2027-01-01",
            "sum_insured": 10000,
            "deductible": 100,
            "policy_version": "motor-rev",
        }
    ]
    claims = [
        {
            "claim_id": "CLM-1",
            "policy_number": "P1",
            "customer_id": "CUSTOMER-1",
            "product": "MOTOR",
            "claim_type": "collision",
            "incident_date": "2026-10-01",
            "reported_date": "2026-10-02",
            "status": "open",
            "claimed_amount": 1500,
            "documents_received": [],
            "claimant_statement": statement,
        }
    ]
    history = [
        {
            "customer_id": "CUSTOMER-1",
            "claim_id": "HIST-1",
            "date": "2026-06-01",
            "type": "collision",
            "amount": 1000,
            "status": "closed",
        }
    ]
    for name, records in (
        ("claims.json", claims),
        ("policies.json", policies),
        ("claim_history.json", history),
    ):
        (data_dir / name).write_text(json.dumps(records), encoding="utf-8")


def _lease(store, run, worker_id=None, *, lease_seconds=60, resume_approval=False):
    return store.acquire(
        run.run_id,
        worker_id or f"worker-{run.run_id}",
        lease_seconds=lease_seconds,
        resume_approval=resume_approval,
    )


def _append(store, run, lease, key, payload):
    if lease.lease_owner is None:
        raise AssertionError("lease owner is required")
    with psycopg.connect(store.dsn) as conn:
        with conn.transaction():
            return store.append(
                conn,
                run.claim_id,
                run.run_id,
                key,
                payload,
                worker_id=lease.lease_owner,
                lease_epoch=lease.lease_epoch,
            )


def _run_async(coroutine):
    loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()
        asyncio.set_event_loop(None)


def test_numbered_migrations_are_repeatable(postgres_url):
    migrate()
    with psycopg.connect(postgres_url) as conn:
        migrations = conn.execute(
            "SELECT version, filename FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert migrations == [
            (1, "001_runtime.sql"),
            (2, "002_persistence.sql"),
            (3, "003_run_leases.sql"),
            (4, "004_runtime_roles.sql"),
            (5, "005_auth.sql"),
            (6, "006_api_contract_versions.sql"),
            (7, "007_payout_dispatch.sql"),
            (8, "008_production_runtime.sql"),
            (9, "009_role_expansion.sql"),
            (10, "010_agent_jobs.sql"),
            (11, "011_claim_status.sql"),
            (12, "012_redis_triage.sql"),
            (13, "013_auto_triage.sql"),
        ]
        assert conn.execute(
            "SELECT extname FROM pg_extension WHERE extname = 'vector'"
        ).fetchone() is not None


def test_runtime_roles_follow_least_privilege_grants(postgres_url):
    with psycopg.connect(postgres_url) as conn:
        assert conn.execute(
            "SELECT has_column_privilege("
            "'claimsense_api_runtime', 'claims', 'claim_version', 'SELECT')"
        ).fetchone()[0]
        assert not conn.execute(
            "SELECT has_column_privilege("
            "'claimsense_api_runtime', 'claims', 'payload', 'SELECT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_table_privilege("
            "'claimsense_evidence_runtime', 'claims', 'SELECT')"
        ).fetchone()[0]
        assert not conn.execute(
            "SELECT has_table_privilege("
            "'claimsense_evidence_runtime', 'outcomes', 'INSERT')"
        ).fetchone()[0]
        assert not conn.execute(
            "SELECT has_table_privilege("
            "'claimsense_evidence_runtime', 'triage_runs', 'SELECT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_column_privilege("
            "'claimsense_decision_runtime', 'claims', 'claim_version', 'SELECT')"
        ).fetchone()[0]
        assert not conn.execute(
            "SELECT has_column_privilege("
            "'claimsense_decision_runtime', 'claims', 'payload', 'SELECT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_table_privilege("
            "'claimsense_decision_runtime', 'outcomes', 'INSERT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_schema_privilege("
            "'claimsense_api_runtime', 'claimsense_checkpoints', 'CREATE')"
        ).fetchone()[0]


def test_migration_provisions_separate_runtime_logins(postgres_url, monkeypatch):
    api_user = "api_" + uuid.uuid4().hex
    evidence_user = "evidence_" + uuid.uuid4().hex
    decision_user = "decision_" + uuid.uuid4().hex
    monkeypatch.setenv("API_DB_USER", api_user)
    monkeypatch.setenv("API_DB_PASSWORD", "test-only-api-password")
    monkeypatch.setenv("EVIDENCE_DB_USER", evidence_user)
    monkeypatch.setenv("EVIDENCE_DB_PASSWORD", "test-only-evidence-password")
    monkeypatch.setenv("DECISION_DB_USER", decision_user)
    monkeypatch.setenv("DECISION_DB_PASSWORD", "test-only-decision-password")

    try:
        migrate()
        _seed_claim(postgres_url)
        api_dsn = make_conninfo(
            postgres_url,
            user=api_user,
            password="test-only-api-password",
        )
        evidence_dsn = make_conninfo(
            postgres_url,
            user=evidence_user,
            password="test-only-evidence-password",
        )
        decision_dsn = make_conninfo(
            postgres_url,
            user=decision_user,
            password="test-only-decision-password",
        )
        with psycopg.connect(api_dsn) as api:
            assert api.execute(
                "SELECT claim_version FROM claims WHERE claim_id = 'C1'"
            ).fetchone() == ("v1",)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                api.execute(
                    "SELECT payload FROM claims WHERE claim_id = 'C1'"
                ).fetchone()
        async def check_checkpoint_role():
            async with postgres_checkpointer(api_dsn) as saver:
                cursor = await saver.conn.execute(
                    "SELECT current_schema(), tableowner FROM pg_tables "
                    "WHERE schemaname = current_schema() AND tablename = 'checkpoints'"
                )
                assert await cursor.fetchone() == {
                    "current_schema": "claimsense_checkpoints",
                    "tableowner": "claimsense_api_runtime",
                }

        _run_async(check_checkpoint_role())
        api_store = RunStore(api_dsn)
        api_run = api_store.start("C1", "api-runtime-request")
        api_lease = api_store.acquire(api_run.run_id, "api-runtime-worker")
        with psycopg.connect(api_dsn) as api:
            with api.transaction():
                api_store.append(
                api,
                "C1",
                api_run.run_id,
                "api-runtime-event",
                {"event": "status"},
                worker_id="api-runtime-worker",
                lease_epoch=api_lease.lease_epoch,
                )
        api_snapshot = api_store.snapshot("C1")
        assert (api_snapshot.claim_version, api_snapshot.watermark) == ("v1", 1)
        with psycopg.connect(evidence_dsn) as evidence:
            assert evidence.execute(
                "SELECT payload FROM claims WHERE claim_id = 'C1'"
            ).fetchone() == ({"status": "open"},)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with evidence.transaction():
                    evidence.execute("SELECT run_id FROM triage_runs").fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with evidence.transaction():
                    evidence.execute(
                        "INSERT INTO outcomes VALUES ('x', 'C1', 'v1', '{}')"
                    )
        with psycopg.connect(decision_dsn) as decision:
            assert decision.execute(
                "SELECT claim_version FROM claims WHERE claim_id = 'C1'"
            ).fetchone() == ("v1",)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with decision.transaction():
                    decision.execute(
                        "SELECT payload FROM claims WHERE claim_id = 'C1'"
                    ).fetchone()
            decision.execute(
                """INSERT INTO outcomes (action_id, claim_id, claim_version, payload)
                   VALUES ('decision-login-test', 'C1', 'v1', %s)""",
                (Jsonb({"decision": "COVERED"}),),
            )
            decision.execute(
                "INSERT INTO payout_intents (action_id, amount, state) "
                "VALUES ('decision-login-test', 10, 'PENDING')"
            )

        with psycopg.connect(postgres_url) as conn:
            assert conn.execute(
                """SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                          rolreplication, rolbypassrls
                   FROM pg_roles WHERE rolname = %s""",
                (api_user,),
            ).fetchone() == (True, False, False, False, False, False)
            assert conn.execute(
                """SELECT 1 FROM pg_auth_members m
                   JOIN pg_roles granted ON granted.oid = m.roleid
                   JOIN pg_roles member ON member.oid = m.member
                   WHERE granted.rolname = 'claimsense_api_runtime'
                     AND member.rolname = %s""",
                (api_user,),
            ).fetchone() is not None
            for username in (evidence_user, decision_user):
                assert conn.execute(
                    """SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                              rolreplication, rolbypassrls
                       FROM pg_roles WHERE rolname = %s""",
                    (username,),
                ).fetchone() == (True, False, False, False, False, False)
    finally:
        with psycopg.connect(postgres_url) as conn:
            conn.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(api_user))
            )
            conn.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(evidence_user))
            )
            conn.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(decision_user))
            )


def test_migration_rejects_shared_runtime_login(postgres_url, monkeypatch):
    monkeypatch.setenv("API_DB_USER", "shared_runtime_login")
    monkeypatch.setenv("API_DB_PASSWORD", "test-only-password")
    monkeypatch.setenv("EVIDENCE_DB_USER", "shared_runtime_login")
    monkeypatch.setenv("EVIDENCE_DB_PASSWORD", "test-only-password")
    monkeypatch.setenv("DECISION_DB_USER", "another_runtime_login")
    monkeypatch.setenv("DECISION_DB_PASSWORD", "test-only-password")

    with pytest.raises(RuntimeError, match="must be different"):
        migrate()


def test_dataset_import_uses_policy_manifest_and_preserves_runtime_state(
    postgres_url, tmp_path
):
    with psycopg.connect(postgres_url) as conn:
        conn.execute(
            """INSERT INTO policy_revisions
                   (product, revision, general_revision, status, effective_from,
                    effective_to, source_checksum)
               VALUES ('GENERAL', 'general-rev', NULL, 'published', NULL, NULL, 'g')"""
        )
        conn.execute(
            """INSERT INTO policy_revisions
                   (product, revision, general_revision, status, effective_from,
                    effective_to, source_checksum)
               VALUES ('MOTOR', 'motor-rev', 'general-rev', 'published',
                       '2020-01-01', '2027-12-31', 'm')"""
        )
    _write_dataset(tmp_path)
    (tmp_path / "customers.json").write_text("must not be loaded", encoding="utf-8")
    (tmp_path / "ground_truth.jsonl").write_text("must not be loaded", encoding="utf-8")

    first = import_dataset(tmp_path, postgres_url)
    assert (first.claims, first.policies, first.history, first.already_imported) == (
        1,
        1,
        1,
        False,
    )

    with psycopg.connect(postgres_url) as conn:
        conn.execute(
            "UPDATE claims SET status = 'completed', claim_version = 'runtime-v2' "
            "WHERE claim_id = 'CLM-1'"
        )
    repeated = import_dataset(tmp_path, postgres_url)
    assert repeated.dataset_revision == first.dataset_revision
    assert repeated.already_imported
    with psycopg.connect(postgres_url) as conn:
        assert conn.execute(
            "SELECT status, claim_version FROM claims WHERE claim_id = 'CLM-1'"
        ).fetchone() == ("completed", "runtime-v2")

    _write_dataset(tmp_path, statement="Replacement content.")
    with pytest.raises(DatasetConflictError, match="another active seed"):
        import_dataset(tmp_path, postgres_url)
    with psycopg.connect(postgres_url) as conn:
        assert conn.execute(
            "SELECT payload->>'claimant_statement' FROM claims WHERE claim_id = 'CLM-1'"
        ).fetchone() == ("Water damaged my car.",)


def test_dataset_import_rejects_missing_policy_manifest_binding(postgres_url, tmp_path):
    _write_dataset(tmp_path)

    with pytest.raises(DatasetImportError, match="no policy-manifest binding"):
        import_dataset(tmp_path, postgres_url)

    with psycopg.connect(postgres_url) as conn:
        assert conn.execute("SELECT count(*) FROM claims").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM dataset_state").fetchone()[0] == 0


def test_dataset_import_rejects_duplicate_claim_ids(postgres_url, tmp_path):
    _write_dataset(tmp_path)
    path = tmp_path / "claims.json"
    claims = json.loads(path.read_text(encoding="utf-8"))
    claims.append(claims[0].copy())
    path.write_text(json.dumps(claims), encoding="utf-8")

    with pytest.raises(DatasetImportError, match="duplicate claim_id"):
        import_dataset(tmp_path, postgres_url)

    with psycopg.connect(postgres_url) as conn:
        assert conn.execute("SELECT count(*) FROM claims").fetchone()[0] == 0


def test_start_is_idempotent_and_serializes_active_claim_runs(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)

    first = store.start("C1", "request-1")
    repeated = store.start("C1", "request-1")

    assert repeated == first
    assert first.thread_id
    assert store.get_by_thread("C1", first.thread_id, "request-1") == first
    with pytest.raises(ActiveRunConflict):
        store.start("C1", "request-2")
    with pytest.raises(IdempotencyConflict):
        store.start("C2", "request-1")
    with pytest.raises(UnknownClaim):
        store.start("missing", "request-3")


def test_concurrent_starts_create_only_one_active_run(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)

    def start(request_id):
        try:
            return store.start("C1", request_id)
        except ActiveRunConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(start, ("request-a", "request-b")))

    assert sum(result is not None for result in results) == 1
    with psycopg.connect(postgres_url) as conn:
        assert conn.execute("SELECT count(*) FROM triage_runs").fetchone()[0] == 1


def test_append_orders_events_and_retries_after_lost_ack(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    lease = _lease(store, run)
    assert lease.lease_owner is not None

    first = _append(store, run, lease, "node-1", {"event": "status", "value": 1})
    retry = _append(store, run, lease, "node-1", {"event": "status", "value": 1})
    second = _append(store, run, lease, "node-2", {"event": "done", "value": 2})

    assert (first.sequence, retry.sequence, second.sequence) == (1, 1, 2)
    assert retry.duplicate
    assert [event.event_key for event in store.read_after("C1", 0)] == [
        "node-1",
        "node-2",
    ]
    assert store.read_after("C1", 1) == [second]
    assert store.read_run_after(run.run_id, 0) == [first, second]
    assert store.snapshot("C1").watermark == 2
    with pytest.raises(IdempotencyConflict):
        _append(store, run, lease, "node-1", {"event": "status", "value": "different"})


def test_expired_run_lease_fences_stale_writer_and_allows_recovery(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    original = _lease(store, run, "worker-1", lease_seconds=3)
    assert original.lease_owner == "worker-1"
    assert store.renew(
        run.run_id, "worker-1", original.lease_epoch, lease_seconds=3
    ) > original.lease_until

    with pytest.raises(RunLeaseConflict):
        _lease(store, run, "worker-duplicate", lease_seconds=3)

    with psycopg.connect(postgres_url) as conn:
        conn.execute(
            "UPDATE triage_runs SET lease_until = clock_timestamp() - interval '1 second' "
            "WHERE run_id = %s",
            (run.run_id,),
        )

    assert [item.run_id for item in store.recoverable_runs()] == [run.run_id]
    recovered = _lease(store, run, "worker-2", lease_seconds=3)
    assert recovered.lease_owner == "worker-2"
    assert recovered.lease_epoch == original.lease_epoch + 1
    with pytest.raises(StaleRunLease):
        store.renew(run.run_id, "worker-1", original.lease_epoch, lease_seconds=3)

    with psycopg.connect(postgres_url) as conn:
        with conn.transaction():
            with pytest.raises(StaleRunLease):
                store.append(
                    conn,
                    run.claim_id,
                    run.run_id,
                    "stale",
                    {"value": "old worker"},
                    worker_id="worker-1",
                    lease_epoch=original.lease_epoch,
                )

    with psycopg.connect(postgres_url) as conn:
        with pytest.raises(StaleRunLease):
            with conn.transaction():
                store.set_status(
                    conn,
                    run.claim_id,
                    run.run_id,
                    "halted",
                    worker_id="worker-1",
                    lease_epoch=original.lease_epoch,
                )
    assert store.get_by_thread("C1", run.thread_id, "request-1").status == "running"

    committed = _append(store, run, recovered, "recovered", {"value": "new worker"})
    assert committed.sequence == 1


def test_approval_pause_releases_lease_and_resume_increments_epoch(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    lease = _lease(store, run)
    assert lease.lease_owner is not None

    with psycopg.connect(postgres_url) as conn:
        with conn.transaction():
            store.set_status(
                conn,
                run.claim_id,
                run.run_id,
                "awaiting_approval",
                worker_id=lease.lease_owner,
                lease_epoch=lease.lease_epoch,
            )

    with pytest.raises(RunLeaseConflict):
        _lease(store, run, "worker-2")
    resumed = _lease(store, run, "worker-2", resume_approval=True)
    assert resumed.status == "running"
    assert resumed.lease_epoch == lease.lease_epoch + 1


def test_incompatible_checkpoint_is_quarantined_and_run_fenced(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    lease = _lease(store, run)
    assert lease.lease_owner is not None

    with psycopg.connect(postgres_url) as conn:
        with conn.transaction():
            store.quarantine_checkpoint(
                conn,
                run.claim_id,
                run.run_id,
                run.thread_id,
                "checkpoint_schema_mismatch",
                worker_id=lease.lease_owner,
                lease_epoch=lease.lease_epoch,
            )

    with psycopg.connect(postgres_url) as conn:
        assert conn.execute(
            "SELECT status FROM triage_runs WHERE run_id = %s", (run.run_id,)
        ).fetchone() == ("halted",)
        assert conn.execute(
            "SELECT thread_id, reason FROM triage_checkpoint_quarantine "
            "WHERE run_id = %s",
            (run.run_id,),
        ).fetchone() == (run.thread_id, "checkpoint_schema_mismatch")


def test_recovery_commits_existing_outcome_before_checkpoint_resume(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    lease = _lease(store, run)
    assert lease.lease_owner is not None
    outcome_payload = {"decision": "COVERED", "payout_amount": 500}

    with psycopg.connect(postgres_url) as conn:
        conn.execute(
            """INSERT INTO outcomes (action_id, claim_id, claim_version, payload)
               VALUES ('action-1', 'C1', 'v1', %s)""",
            (Jsonb(outcome_payload),),
        )
    with psycopg.connect(postgres_url) as conn:
        with conn.transaction():
            reconciled = store.reconcile_outcome(
                conn,
                run.claim_id,
                run.run_id,
                worker_id=lease.lease_owner,
                lease_epoch=lease.lease_epoch,
            )

    assert reconciled is not None
    assert reconciled.payload == {
        "event": "done",
        "data": {"action_id": "action-1", "payload": outcome_payload},
    }
    assert store.get_by_thread("C1", run.thread_id, "request-1").status == "completed"
    assert store.read_run_after(run.run_id, 0) == [reconciled]


def test_recovery_checks_existing_outcome_before_loading_checkpoint(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    _lease(store, run, "worker-1", lease_seconds=3)
    with psycopg.connect(postgres_url) as conn:
        conn.execute(
            "UPDATE triage_runs SET lease_until = clock_timestamp() - "
            "interval '1 second' WHERE run_id = %s",
            (run.run_id,),
        )
        conn.execute(
            """INSERT INTO outcomes (action_id, claim_id, claim_version, payload)
               VALUES ('action-1', 'C1', 'v1', %s)""",
            (Jsonb({"decision": "COVERED"}),),
        )

    class MustNotLoadCheckpoint:
        async def aget_state(self, config):
            raise AssertionError("checkpoint was loaded before outcome reconciliation")

    recovered = _run_async(recover_expired_runs(store, MustNotLoadCheckpoint()))
    assert len(recovered) == 1
    assert recovered[0].action == "completed"


def test_recovery_quarantines_checkpoint_with_wrong_claim(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    _lease(store, run, "worker-1", lease_seconds=3)
    with psycopg.connect(postgres_url) as conn:
        conn.execute(
            "UPDATE triage_runs SET lease_until = clock_timestamp() - "
            "interval '1 second' WHERE run_id = %s",
            (run.run_id,),
        )

    class WrongClaimGraph:
        async def aget_state(self, config):
            return SimpleNamespace(
                values={"claim_id": "OTHER", "thread_id": run.thread_id},
                next=("load_claim",),
                tasks=[],
            )

    recovered = _run_async(recover_expired_runs(store, WrongClaimGraph()))
    assert recovered[0].action == "quarantined"
    assert recovered[0].snapshot is None
    with psycopg.connect(postgres_url) as conn:
        assert conn.execute(
            "SELECT reason FROM triage_checkpoint_quarantine WHERE run_id = %s",
            (run.run_id,),
        ).fetchone() == ("checkpoint_claim_mismatch",)


@pytest.mark.parametrize(
    ("stop_reason", "status"),
    [(None, "completed"), ("validation_failed", "halted"), ("rejected_by_handler", "rejected")],
)
def test_recovery_preserves_terminal_checkpoint_status(postgres_url, stop_reason, status):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")

    class FinishedGraph:
        async def aget_state(self, config):
            return SimpleNamespace(
                values={
                    "claim_id": run.claim_id,
                    "thread_id": run.thread_id,
                    "stop_reason": stop_reason,
                },
                next=(),
                tasks=(),
            )

    recovered = _run_async(recover_expired_runs(store, FinishedGraph()))
    assert [result.action for result in recovered] == [status]
    stored = store.get_by_thread(run.claim_id, run.thread_id, run.request_id)
    assert stored.status == status
    assert stored.lease_owner is None


def test_recovery_skips_run_completed_after_candidate_scan(postgres_url, monkeypatch):
    _seed_claim(postgres_url)
    _seed_claim(postgres_url, "C2")
    store = RunStore(postgres_url)
    first = store.start("C1", "request-1")
    second = store.start("C2", "request-2")
    scanned = store.recoverable_runs()
    lease = _lease(store, first)
    with psycopg.connect(postgres_url) as conn:
        store.set_status(
            conn, first.claim_id, first.run_id, "completed",
            worker_id=lease.lease_owner, lease_epoch=lease.lease_epoch,
        )
    monkeypatch.setattr(store, "recoverable_runs", lambda: scanned)

    class EmptyGraph:
        async def aget_state(self, config):
            return None

    recovered = _run_async(recover_expired_runs(store, EmptyGraph()))
    assert [(result.run.run_id, result.action) for result in recovered] == [
        (second.run_id, "start"),
    ]


def test_recovery_skips_run_whose_lease_expires_during_checkpoint_read(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")

    class SlowGraph:
        async def aget_state(self, config):
            with psycopg.connect(postgres_url) as conn:
                conn.execute(
                    "UPDATE triage_runs SET lease_until = clock_timestamp() "
                    "WHERE run_id = %s",
                    (run.run_id,),
                )
            return None

    assert _run_async(recover_expired_runs(store, SlowGraph())) == []
    assert [candidate.run_id for candidate in store.recoverable_runs()] == [run.run_id]


def test_rolled_back_append_does_not_consume_a_sequence(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    lease = _lease(store, run)
    assert lease.lease_owner is not None

    with psycopg.connect(postgres_url) as conn:
        with pytest.raises(RuntimeError, match="rollback test"):
            with conn.transaction():
                store.append(
                    conn,
                    "C1",
                    run.run_id,
                    "rolled-back",
                    {"value": 1},
                    worker_id=lease.lease_owner,
                    lease_epoch=lease.lease_epoch,
                )
                raise RuntimeError("rollback test")

    committed = _append(store, run, lease, "committed", {"value": 2})
    assert committed.sequence == 1
    assert [event.event_key for event in store.read_after("C1", 0)] == ["committed"]


def test_concurrent_event_commits_follow_claim_sequence(postgres_url):
    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    lease = _lease(store, run)
    assert lease.lease_owner is not None
    first_reserved = threading.Event()
    second_started = threading.Event()

    def first_writer():
        with psycopg.connect(postgres_url) as conn:
            with conn.transaction():
                event = store.append(
                    conn,
                    "C1",
                    run.run_id,
                    "first",
                    {"value": 1},
                    worker_id=lease.lease_owner,
                    lease_epoch=lease.lease_epoch,
                )
                first_reserved.set()
                assert second_started.wait(timeout=5)
                time.sleep(0.1)
                return event

    def second_writer():
        assert first_reserved.wait(timeout=5)
        second_started.set()
        return _append(store, run, lease, "second", {"value": 2})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(first_writer)
        second = pool.submit(second_writer)
        assert first.result(timeout=10).sequence == 1
        assert second.result(timeout=10).sequence == 2

    assert [event.event_key for event in store.read_after("C1", 0)] == [
        "first",
        "second",
    ]


def test_outbox_rejects_duplicate_intents_for_one_outcome_action(postgres_url):
    store = RunStore(postgres_url)
    with psycopg.connect(postgres_url) as conn:
        with conn.transaction():
            conn.execute(
                """INSERT INTO outcomes (action_id, claim_id, claim_version, payload)
                   VALUES (%s, %s, %s, %s)""",
                ("outcome-1", "C1", "v1", Jsonb({"decision": "COVERED"})),
            )
            conn.execute(
                """INSERT INTO delivery_outbox (action_id, outcome_id, action_kind)
                   VALUES (%s, %s, %s)""",
                ("action-1", "outcome-1", "issue_payout"),
            )
            with pytest.raises(psycopg.errors.UniqueViolation):
                with conn.transaction():
                    conn.execute(
                        """INSERT INTO delivery_outbox
                               (action_id, outcome_id, action_kind)
                           VALUES (%s, %s, %s)""",
                        ("action-2", "outcome-1", "issue_payout"),
                    )
    assert store.outcome_for("C1", "v1") == (
        "outcome-1",
        {"decision": "COVERED"},
    )


class _PausedState(TypedDict):
    claim_id: str
    thread_id: str


def test_checkpointer_resumes_a_paused_graph_after_reopen(postgres_url):
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt

    _seed_claim(postgres_url)
    store = RunStore(postgres_url)
    run = store.start("C1", "request-1")
    lease = _lease(store, run, lease_seconds=3)
    assert lease.lease_epoch > 0

    def pause(state: _PausedState) -> _PausedState:
        interrupt("review")
        return state

    builder = StateGraph(_PausedState)
    builder.add_node("pause", pause)
    builder.add_edge(START, "pause")
    builder.add_edge("pause", END)
    config = {"configurable": {"thread_id": run.thread_id}}

    async def exercise():
        async with postgres_checkpointer(postgres_url) as saver:
            graph = builder.compile(checkpointer=saver)
            await graph.ainvoke(
                {"claim_id": "C1", "thread_id": run.thread_id}, config
            )
            paused = await graph.aget_state(config)
            assert paused.next == ("pause",)

        with psycopg.connect(postgres_url) as conn:
            conn.execute(
                "UPDATE triage_runs SET lease_until = clock_timestamp() - "
                "interval '1 second' WHERE run_id = %s",
                (run.run_id,),
            )

        async with postgres_checkpointer(postgres_url) as saver:
            graph = builder.compile(checkpointer=saver)
            results = await recover_expired_runs(store, graph)
            assert len(results) == 1
            assert results[0].action == "awaiting_approval"
            assert results[0].snapshot.next == ("pause",)
            resumed = await graph.aget_state(config)
            assert resumed.values == {
                "claim_id": "C1",
                "thread_id": run.thread_id,
            }
            assert resumed.next == ("pause",)

        paused_run = store.get_by_thread("C1", run.thread_id, "request-1")
        assert paused_run.status == "awaiting_approval"
        assert paused_run.lease_owner is None
        assert paused_run.lease_until is None

    _run_async(exercise())
