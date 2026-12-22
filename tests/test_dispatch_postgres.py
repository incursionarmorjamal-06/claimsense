"""Integration checks against a disposable PostgreSQL schema, isolated per test."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from mcp_server.dispatch import DeliveryState, Dispatcher, Receipt, Refusal
from mcp_server.outbox import PostgresOutbox
from mcp_server.simulator import PayoutSimulator


@pytest.fixture
def outbox_dsn():
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set TEST_DATABASE_URL to a disposable PostgreSQL database")
    schema = f"test_dispatch_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    scoped = make_conninfo(dsn, client_encoding="UTF8", options=f"-csearch_path={schema}")
    try:
        with psycopg.connect(scoped) as db:
            db.execute("""
                CREATE TABLE payout_outbox (
                    action_id text PRIMARY KEY,
                    amount bigint NOT NULL CHECK (amount > 0),
                    destination_ref text NOT NULL,
                    delivery_state text NOT NULL DEFAULT 'PENDING',
                    lease_epoch bigint NOT NULL DEFAULT 0,
                    lease_until timestamptz,
                    attempt_count integer NOT NULL DEFAULT 0,
                    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                    receipt text
                );
                CREATE TABLE payout_delivery_audit (
                    action_id text NOT NULL REFERENCES payout_outbox,
                    lease_epoch bigint NOT NULL,
                    state text NOT NULL,
                    receipt text,
                    PRIMARY KEY (action_id, lease_epoch, state)
                );
                CREATE TABLE payout_delivery_events (LIKE payout_delivery_audit INCLUDING ALL);
                INSERT INTO payout_outbox (action_id, amount, destination_ref)
                VALUES ('a1', 5000, 'reviewed-destination');
            """)
        yield scoped
    finally:
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_process_exit_after_acceptance_recovers_one_payout(outbox_dsn, tmp_path):
    simulator_path = tmp_path / "simulator.sqlite"
    child = subprocess.run(
        [sys.executable, "-c", """
import os
from pathlib import Path
from mcp_server.dispatch import Dispatcher
from mcp_server.outbox import PostgresOutbox
from mcp_server.simulator import PayoutSimulator

class InterruptedSimulator(PayoutSimulator):
    def send(self, **kwargs):
        super().send(**kwargs)
        os._exit(79)

outbox = PostgresOutbox(os.environ["TEST_DISPATCH_DSN"])
simulator = InterruptedSimulator(Path(os.environ["TEST_SIMULATOR_PATH"]), outbox.active_payout)
Dispatcher(outbox, simulator).dispatch_once()
"""],
        env={**os.environ, "TEST_DISPATCH_DSN": outbox_dsn,
             "TEST_SIMULATOR_PATH": str(simulator_path)},
        capture_output=True, text=True, timeout=20,
    )
    assert child.returncode == 79, child.stderr

    outbox = PostgresOutbox(outbox_dsn)
    with psycopg.connect(outbox_dsn) as db:
        assert db.execute(
            "SELECT delivery_state, lease_epoch, receipt FROM payout_outbox"
        ).fetchone() == ("IN_FLIGHT", 1, None)
        db.execute("UPDATE payout_outbox SET lease_until = clock_timestamp() - interval '1 second'")
    assert outbox.active_payout("a1", 1) is None
    assert not outbox.update_delivery(
        action_id="a1", lease_epoch=1, expected_state="IN_FLIGHT",
        state=DeliveryState.SUCCEEDED, receipt=Receipt("late"),
    )

    [unknown] = outbox.unknown_payouts()
    simulator = PayoutSimulator(simulator_path, outbox.active_payout)
    recovered = Dispatcher(outbox, simulator)
    assert recovered.reconcile(unknown)
    assert not recovered.dispatch_once()
    assert simulator.send(
        action_id="a1", lease_epoch=1, amount=5000, destination_ref="reviewed-destination",
    ) is Refusal.STALE_LEASE
    assert not outbox.update_delivery(
        action_id="a1", lease_epoch=1, expected_state="IN_FLIGHT",
        state=DeliveryState.SUCCEEDED, receipt=Receipt("late"),
    )

    with psycopg.connect(outbox_dsn) as db:
        assert db.execute(
            "SELECT delivery_state, receipt, attempt_count FROM payout_outbox"
        ).fetchone() == ("SUCCEEDED", "simulated:a1", 1)
        expected = [("SUCCEEDED", "simulated:a1"), ("UNKNOWN", None)]
        assert db.execute(
            "SELECT state, receipt FROM payout_delivery_events ORDER BY state"
        ).fetchall() == expected
        assert db.execute(
            "SELECT state, receipt FROM payout_delivery_audit ORDER BY state"
        ).fetchall() == expected
    with closing(sqlite3.connect(simulator_path)) as simulator:
        assert simulator.execute("SELECT * FROM simulated_payouts").fetchall() == [
            ("a1", 5000, "reviewed-destination"),
        ]


def test_delivery_event_failure_rolls_back_receipt_and_audit(outbox_dsn):
    outbox = PostgresOutbox(outbox_dsn)
    payout = outbox.claim_due()
    assert payout is not None
    assert outbox.claim_due() is None
    with psycopg.connect(outbox_dsn) as db:
        db.execute("ALTER TABLE payout_delivery_events ADD CHECK (state <> 'SUCCEEDED')")
    with pytest.raises(psycopg.errors.CheckViolation):
        outbox.update_delivery(
            action_id=payout.action_id, lease_epoch=payout.lease_epoch, expected_state="IN_FLIGHT",
            state=DeliveryState.SUCCEEDED, receipt=Receipt("receipt"),
        )
    with psycopg.connect(outbox_dsn) as db:
        assert db.execute(
            "SELECT delivery_state, receipt FROM payout_outbox"
        ).fetchone() == ("IN_FLIGHT", None)
        assert db.execute("SELECT count(*) FROM payout_delivery_audit").fetchone() == (0,)
