"""Local payout simulator with durable, idempotent acceptance."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable

from mcp_server.dispatch import LeasedPayout, Lookup, Receipt, Refusal


class PayoutSimulator:
    def __init__(self, path: Path, active_payout: Callable[[str, int], LeasedPayout | None]) -> None:
        self.path = path
        self.active_payout = active_payout
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS simulated_payouts (
                    action_id TEXT PRIMARY KEY, amount INTEGER NOT NULL,
                    destination_ref TEXT NOT NULL
                )
                """
            )

    def send(
        self, *, action_id: str, lease_epoch: int, amount: int, destination_ref: str,
    ) -> Receipt | Refusal:
        with closing(sqlite3.connect(self.path)) as db, db:
            # Serialize acceptance with absence checks. A sender that resumes after
            # reconciliation has started must revalidate its lease before acceptance.
            db.execute("BEGIN IMMEDIATE")
            payout = self.active_payout(action_id, lease_epoch)
            if payout is None:
                return Refusal.STALE_LEASE
            if (payout.amount, payout.destination_ref) != (amount, destination_ref):
                return Refusal.PERMANENT
            db.execute(
                """INSERT INTO simulated_payouts VALUES (?, ?, ?)
                   ON CONFLICT (action_id) DO NOTHING""",
                (action_id, amount, destination_ref),
            )
            stored = db.execute(
                "SELECT amount, destination_ref FROM simulated_payouts WHERE action_id = ?",
                (action_id,),
            ).fetchone()
        if stored != (amount, destination_ref):
            return Refusal.PERMANENT
        return Receipt(f"simulated:{action_id}")

    def lookup(self, action_id: str) -> Receipt | Lookup:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT 1 FROM simulated_payouts WHERE action_id = ?", (action_id,),
            ).fetchone()
        return Receipt(f"simulated:{action_id}") if row else Lookup.ABSENT
