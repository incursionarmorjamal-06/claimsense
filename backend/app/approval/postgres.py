"""Bind the interactive checkpoint to the approval ledger and payout outbox."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from backend.app.approval.service import CommitReceipt, ReviewContext, ReviewError, freeze_proposal
from backend.app.contracts import ClauseHit, TriageResult


def stage_approval(
    dsn: str, result: TriageResult, checkpoint_id: str, fingerprint: str,
    reviewer_id: str, organization: str, ttl_seconds: int,
    *, enqueue: Callable[[psycopg.Connection, str], None] | None = None,
) -> str:
    claim_id, thread_id = result.claim_id, result.thread_id
    claim_version, proposal_version = result.claim_version, result.proposal_version
    if claim_version is None or proposal_version is None or ttl_seconds <= 0:
        raise ReviewError("stale_proposal")
    context = ReviewContext(claim_id, organization, claim_version, claim_version,
                            thread_id, thread_id, "awaiting_approval", 0)
    action, frozen, action_hash = freeze_proposal(
        context, result, [ClauseHit.model_validate(row) for row in result.citation_snapshots],
    )
    with psycopg.connect(dsn) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"proposal:{claim_id}",))
        db.execute("SELECT pg_advisory_xact_lock_shared(45217003)")
        claim = db.execute("SELECT claim_version FROM claims WHERE claim_id=%s",
                           (claim_id,)).fetchone()
        current = db.execute(
            """SELECT thread_id, checkpoint_id, claim_version, source_fingerprint, proposal_version
               FROM triage_api_proposals WHERE claim_id=%s ORDER BY proposal_version DESC LIMIT 1""",
            (claim_id,),
        ).fetchone()
        if claim != (fingerprint,):
            raise ReviewError("stale_claim")
        if current != (thread_id, checkpoint_id, claim_version, fingerprint, proposal_version):
            raise ReviewError("stale_proposal")
        prior = db.execute(
            """SELECT approval_id, reviewer_id, action_hash, status
               FROM approvals WHERE proposal_id=%s""", (checkpoint_id,),
        ).fetchone()
        if prior:
            if prior[1:] not in ((reviewer_id, action_hash, "approved"),
                                 (reviewer_id, action_hash, "consumed")):
                raise ReviewError("review_closed")
            approval_id = str(prior[0])
            if enqueue is not None:
                enqueue(db, approval_id)
            return approval_id
        if db.execute("SELECT 1 FROM outcomes WHERE claim_id=%s AND claim_version=%s",
                      (claim_id, fingerprint)).fetchone():
            raise ReviewError("review_closed")
        db.execute(
            """UPDATE triage_runs SET status='halted'
               WHERE claim_id=%s AND status='awaiting_approval' AND run_id<>%s
                 AND NOT EXISTS (
                     SELECT 1 FROM claim_proposals p JOIN approvals a USING (proposal_id)
                     WHERE p.run_id=triage_runs.run_id
                       AND a.status='approved' AND a.expires_at>clock_timestamp()
                 )""", (claim_id, thread_id),
        )
        db.execute(
            """INSERT INTO triage_runs (run_id, claim_id, request_id, thread_id, claim_version, status)
               VALUES (%s,%s,%s,%s,%s,'awaiting_approval')""",
            (thread_id, claim_id, f"checkpoint:{checkpoint_id}", thread_id, fingerprint),
        )
        db.execute(
            """INSERT INTO claim_proposals
                   (proposal_id, claim_id, run_id, source_claim_version,
                    proposal_version, action_hash, payload, citations)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (checkpoint_id, claim_id, thread_id, fingerprint, proposal_version, action_hash,
             Jsonb({"action": action, "organization": organization}),
             Jsonb(json.loads(frozen)["citation_snapshots"])),
        )
        approval_id = uuid4().hex
        db.execute(
            """INSERT INTO approvals
                   (approval_id, proposal_id, claim_id, source_claim_version, proposal_version,
                    action_hash, reviewer_id, expires_at, status, request_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s),'approved',%s)""",
            (approval_id, checkpoint_id, claim_id, fingerprint, proposal_version, action_hash,
             reviewer_id, ttl_seconds, f"checkpoint:{checkpoint_id}"),
        )
        if enqueue is not None:
            enqueue(db, approval_id)
        return approval_id


class PostgresApprovalBackend:
    """MCP may only commit the immutable action identified by a recorded approval."""

    def __init__(self, dsn: str):
        self.dsn = dsn

    def authorize(self, approval_id: str, action_kind: str, *, expected_claim_id: str) -> None:
        # The only wired mutation is record_decision, which performs authorization in commit().
        raise ReviewError("wrong_action")

    def commit(self, approval_id: str, action_kind: str, *, expected_claim_id: str) -> CommitReceipt:
        if action_kind != "record_decision":
            raise ReviewError("wrong_action")
        with psycopg.connect(self.dsn) as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (f"proposal:{expected_claim_id}",))
            row = db.execute(
                """SELECT a.claim_id, a.source_claim_version, a.proposal_version, a.action_hash,
                          a.reviewer_id, a.status, a.expires_at>clock_timestamp(), p.action_hash,
                          p.payload, p.run_id, r.status, p.citations
                   FROM approvals a JOIN claim_proposals p USING (proposal_id)
                   JOIN triage_runs r ON r.run_id=p.run_id WHERE a.approval_id=%s""",
                (approval_id,),
            ).fetchone()
            if row is None:
                raise ReviewError("approval_not_found")
            (claim_id, fingerprint, version, action_hash, reviewer_id, status, valid_time,
             proposal_hash, record, thread_id, run_status, citations) = row
            if claim_id != expected_claim_id:
                raise ReviewError("claim_mismatch")
            action = record["action"]
            if hashlib.sha256(action.encode()).hexdigest() != action_hash or proposal_hash != action_hash:
                raise ReviewError("approval_revoked")
            payload = json.loads(action)["payload"]
            outcome_id = approval_id
            if status == "consumed":
                outcome = db.execute("SELECT 1 FROM outcomes WHERE action_id=%s", (outcome_id,)).fetchone()
                if outcome:
                    return CommitReceipt(outcome_id, (outcome_id,) if payload["payout_amount"] else ())
                raise ReviewError("approval_revoked")
            if status != "approved" or run_status != "awaiting_approval":
                raise ReviewError("approval_revoked")
            if not valid_time:
                raise ReviewError("approval_expired")
            reviewer = db.execute(
                """SELECT 1 FROM reviewers WHERE reviewer_id=%s AND organization=%s AND enabled
                   AND role IN ('reviewer','admin')
                   AND (role='admin' OR %s=ANY(claim_ids))
                   AND 'record_decision'=ANY(action_kinds)
                   AND payout_limit >= %s""",
                (reviewer_id, record["organization"], claim_id, payload["payout_amount"]),
            ).fetchone()
            if not reviewer:
                raise ReviewError("reviewer_forbidden")
            db.execute("SELECT pg_advisory_xact_lock_shared(45217003)")
            claim = db.execute("SELECT claim_version FROM claims WHERE claim_id=%s",
                               (claim_id,)).fetchone()
            mapped = db.execute("SELECT version FROM api_claim_versions WHERE claim_id=%s",
                                (claim_id,)).fetchone()
            if claim != (fingerprint,) or mapped != (payload["claim_version"],):
                raise ReviewError("stale_claim")
            latest = db.execute(
                """SELECT proposal_version, thread_id FROM triage_api_proposals
                   WHERE claim_id=%s ORDER BY proposal_version DESC LIMIT 1""", (claim_id,),
            ).fetchone()
            if latest != (version, thread_id):
                raise ReviewError("stale_proposal")
            db.execute(
                """INSERT INTO outcomes (action_id, claim_id, claim_version, payload)
                   VALUES (%s,%s,%s,%s)""",
                (outcome_id, claim_id, fingerprint, Jsonb({**payload, "citations": citations})),
            )
            db.execute("UPDATE claims SET status='approved' WHERE claim_id=%s", (claim_id,))
            amount = payload["payout_amount"]
            if amount:
                db.execute("INSERT INTO payout_outbox (action_id, amount, destination_ref) VALUES (%s,%s,%s)",
                           (outcome_id, amount, f"simulated:{outcome_id}"))
            db.execute("UPDATE approvals SET status='consumed', consumed_at=clock_timestamp() WHERE approval_id=%s",
                       (approval_id,))
            db.execute("UPDATE triage_runs SET status='completed' WHERE run_id=%s", (thread_id,))
            db.execute(
                """INSERT INTO audit_events (claim_id, run_id, approval_id, action_id, event, payload)
                   VALUES (%s,%s,%s,%s,'outcome_recorded',%s)""",
                (claim_id, thread_id, approval_id, outcome_id, Jsonb({"reviewer_id": reviewer_id})),
            )
            return CommitReceipt(outcome_id, (outcome_id,) if amount else ())
