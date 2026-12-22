"""PostgreSQL adapter for the 03/03B-approved payout outbox boundary."""

import psycopg

from mcp_server.dispatch import DeliveryState, LeasedPayout, Receipt


class PostgresOutbox:
    def __init__(self, dsn: str, *, lease_seconds: int = 30) -> None:
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        self.dsn = dsn
        self.lease_seconds = lease_seconds

    def claim_due(self) -> LeasedPayout | None:
        with psycopg.connect(self.dsn) as db:
            row = db.execute(
                """
                WITH due AS (
                    SELECT action_id FROM payout_outbox
                    WHERE delivery_state = 'PENDING' AND next_attempt_at <= clock_timestamp()
                    ORDER BY next_attempt_at, action_id
                    LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE payout_outbox AS p
                SET delivery_state = 'IN_FLIGHT',
                    lease_epoch = p.lease_epoch + 1,
                    lease_until = clock_timestamp() + make_interval(secs => %s),
                    attempt_count = p.attempt_count + 1
                FROM due WHERE p.action_id = due.action_id
                RETURNING p.action_id, p.lease_epoch, p.attempt_count, p.amount, p.destination_ref
                """,
                (self.lease_seconds,),
            ).fetchone()
        return LeasedPayout(*row) if row else None

    def active_payout(self, action_id: str, lease_epoch: int) -> LeasedPayout | None:
        with psycopg.connect(self.dsn) as db:
            row = db.execute(
                """
                SELECT action_id, lease_epoch, attempt_count, amount, destination_ref
                FROM payout_outbox WHERE action_id = %s AND lease_epoch = %s
                    AND delivery_state = 'IN_FLIGHT' AND lease_until > clock_timestamp()
                """,
                (action_id, lease_epoch),
            ).fetchone()
        return LeasedPayout(*row) if row else None

    def delivery_status(self, action_id: str) -> tuple[int, str] | None:
        with psycopg.connect(self.dsn) as db:
            row = db.execute(
                """SELECT lease_epoch, delivery_state
                   FROM payout_outbox WHERE action_id = %s""",
                (action_id,),
            ).fetchone()
        if row is None:
            return None
        return int(row[0]), str(row[1])

    def unknown_payouts(self) -> list[LeasedPayout]:
        with psycopg.connect(self.dsn) as db:
            expired = db.execute(
                """
                UPDATE payout_outbox SET delivery_state = 'UNKNOWN', lease_until = NULL
                WHERE delivery_state = 'IN_FLIGHT' AND lease_until <= clock_timestamp()
                RETURNING action_id, lease_epoch
                """
            ).fetchall()
            for action_id, epoch in expired:
                self._record_transition(db, action_id, epoch, DeliveryState.UNKNOWN, None)
            rows = db.execute(
                """
                SELECT action_id, lease_epoch, attempt_count, amount, destination_ref
                FROM payout_outbox WHERE delivery_state = 'UNKNOWN' ORDER BY action_id
                """
            ).fetchall()
        return [LeasedPayout(*row) for row in rows]

    def update_delivery(
        self, *, action_id: str, lease_epoch: int, expected_state: str,
        state: DeliveryState, receipt: Receipt | None = None,
        retry_delay_seconds: int | None = None,
    ) -> bool:
        reference = receipt.reference if receipt else None
        with psycopg.connect(self.dsn) as db:
            updated = db.execute(
                """
                UPDATE payout_outbox
                SET delivery_state = %s, receipt = %s, lease_until = NULL,
                    next_attempt_at = clock_timestamp() + make_interval(secs => %s)
                WHERE action_id = %s AND lease_epoch = %s AND delivery_state = %s
                    AND (delivery_state <> 'IN_FLIGHT' OR lease_until > clock_timestamp())
                RETURNING action_id
                """,
                (state.value, reference, retry_delay_seconds or 0,
                 action_id, lease_epoch, expected_state),
            ).fetchone()
            if updated is None:
                return False
            self._record_transition(db, action_id, lease_epoch, state, reference)
        return True

    @staticmethod
    def _record_transition(
        db: psycopg.Connection, action_id: str, epoch: int, state: DeliveryState,
        receipt: str | None,
    ) -> None:
        values = (action_id, epoch, state.value, receipt)
        db.execute(
            """INSERT INTO payout_delivery_audit (action_id, lease_epoch, state, receipt)
               VALUES (%s, %s, %s, %s)""", values,
        )
        db.execute(
            """INSERT INTO payout_delivery_events (action_id, lease_epoch, state, receipt)
               VALUES (%s, %s, %s, %s)""", values,
        )
