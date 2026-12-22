"""Versioned, action-bound review over the TDD 03 transaction boundary."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol

from backend.app.contracts import ClauseHit, TriageResult
from backend.app.guards.guardrails import screen_claimant_text


class ReviewError(ValueError):
    """Stable service error code for the transport to map."""


@dataclass(frozen=True)
class ReviewContext:
    claim_id: str
    organization: str
    claim_version: int
    run_claim_version: int
    run_id: str
    thread_id: str
    state: str
    fence: int


@dataclass(frozen=True)
class Proposal:
    context: ReviewContext
    version: int
    action_kind: str
    frozen_action: str
    frozen_result: str
    action_hash: str
    payout_amount: int


@dataclass(frozen=True)
class Reviewer:
    organization: str
    role: str
    enabled: bool
    claim_ids: frozenset[str]
    action_kinds: frozenset[str]
    payout_limit: int


@dataclass(frozen=True)
class ReviewRequest:
    reviewer_id: str
    choice: Literal["approve", "reject", "edit"]
    expected_claim_version: int
    expected_proposal_version: int
    note: str = ""
    payout_override: int | None = None


@dataclass(frozen=True)
class Disposition:
    approval_id: str | None
    claim_id: str
    claim_version: int
    proposal_version: int
    action_hash: str
    reviewer_id: str
    expires_at: datetime | None
    choice: Literal["approve", "reject"]


@dataclass(frozen=True)
class CommitReceipt:
    outcome_id: str
    action_ids: tuple[str, ...]


class ReviewTransaction(Protocol):
    """Adapters hold the claim lock before the proposal lock until transaction exit."""

    def lock_run(self, run_id: str, fence: int) -> ReviewContext: ...
    def lock_thread(self, thread_id: str) -> ReviewContext: ...
    def proposal_for_run(self, run_id: str) -> Proposal | None: ...
    def current_proposal(self, claim_id: str) -> Proposal | None: ...
    def next_proposal_version(self, claim_id: str) -> int: ...

    def save_proposal_and_event(self, proposal: Proposal) -> None:
        """Insert the proposal, transition the run and append approval_required."""

    def previous_review(
        self, thread_id: str, request_id: str
    ) -> tuple[ReviewRequest, Disposition] | None: ...

    def review_is_closed(self, claim_id: str, proposal_version: int) -> bool: ...

    def save_review(
        self, context: ReviewContext, request_id: str, request: ReviewRequest,
        disposition: Disposition,
    ) -> None:
        """Store the request and approval, or close the run on rejection."""


    def lock_approval(
        self, approval_id: str, expected_claim_id: str
    ) -> tuple[ReviewContext, Proposal, Disposition]:
        """Resolve approval and lock claim then proposal. Reject a mismatched claim."""

    def receipt_for_approval(self, approval_id: str) -> CommitReceipt | None: ...

    def record_outcome(
        self, context: ReviewContext, proposal: Proposal, approval: Disposition
    ) -> CommitReceipt:
        """Consume approval and write outcome, versions, timeline, audit and payout intent atomically."""


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def freeze_proposal(
    context: ReviewContext, result: TriageResult, citations: Sequence[ClauseHit]
) -> tuple[str, str, str]:
    if (result.claim_id, result.thread_id) != (context.claim_id, context.thread_id):
        raise ReviewError("result_scope_mismatch")
    if result.status != "awaiting_approval":
        raise ReviewError("invalid_result_state")
    if result.decision not in ("COVERED", "NOT_COVERED"):
        raise ReviewError("action_disabled")
    if result.payout_amount < 0 or (result.decision == "NOT_COVERED" and result.payout_amount):
        raise ReviewError("invalid_payout")
    screened = screen_claimant_text(result.rationale)
    if not screened.allowed or screened.codes:
        raise ReviewError("unsafe_rationale")

    cited = set(result.cited_clauses)
    if result.primary_clause not in cited:
        raise ReviewError("invalid_citations")
    snapshots = {}
    for citation in citations:
        if citation.clause_id not in cited:
            continue
        if citation.clause_id in snapshots or not citation.policy_version or not citation.content_hash:
            raise ReviewError("invalid_citations")
        snapshots[citation.clause_id] = citation.model_dump(exclude={"score"})
    if cited != snapshots.keys():
        raise ReviewError("invalid_citations")

    ordered_snapshots = [snapshots[clause_id] for clause_id in sorted(snapshots)]
    frozen_action = _canonical({
        "schema_version": 1,
        "action_kind": "record_decision",
        "payload": {
            "claim_id": context.claim_id,
            "claim_version": context.claim_version,
            "decision": result.decision,
            "primary_clause": result.primary_clause,
            "payout_amount": result.payout_amount,
            "rationale": result.rationale,
        },
        "evidence": [
            {key: snapshot[key] for key in ("clause_id", "policy_version", "content_hash")}
            for snapshot in ordered_snapshots
        ],
    })
    frozen_result = _canonical({
        **result.model_dump(mode="json"),
        "citation_snapshots": ordered_snapshots,
    })
    return frozen_action, frozen_result, hashlib.sha256(frozen_action.encode("utf-8")).hexdigest()


class ApprovalService:
    def __init__(
        self,
        transaction: Callable[[], AbstractContextManager[ReviewTransaction]],
        reviewers: Mapping[str, Reviewer],
        clock: Callable[[], datetime],
        approval_ttl: timedelta,
        new_approval_id: Callable[[], str],
    ) -> None:
        if approval_ttl <= timedelta(0):
            raise ValueError("approval_ttl must be positive")
        self._transaction = transaction
        self._reviewers = reviewers
        self._clock = clock
        self._approval_ttl = approval_ttl
        self._new_approval_id = new_approval_id

    def save_proposal(
        self, run_id: str, expected_claim_version: int, result: TriageResult,
        citations: Sequence[ClauseHit], *, fence: int,
    ) -> Proposal:
        with self._transaction() as tx:
            context = tx.lock_run(run_id, fence)
            if context.claim_version != expected_claim_version or (
                context.run_claim_version != expected_claim_version
            ):
                raise ReviewError("stale_claim")
            action, frozen_result, action_hash = freeze_proposal(context, result, citations)
            existing = tx.proposal_for_run(run_id)
            if existing is not None:
                if (existing.frozen_action, existing.frozen_result) != (action, frozen_result):
                    raise ReviewError("proposal_conflict")
                return existing
            if context.state != "running":
                raise ReviewError("run_not_active")
            proposal = Proposal(
                context, tx.next_proposal_version(context.claim_id), "record_decision",
                action, frozen_result, action_hash, result.payout_amount,
            )
            tx.save_proposal_and_event(proposal)
            return proposal

    def _authorize(self, reviewer_id: str, proposal: Proposal) -> None:
        reviewer = self._reviewers.get(reviewer_id)
        context = proposal.context
        if (
            reviewer is None
            or not reviewer.enabled
            or reviewer.role not in {"reviewer", "admin"}
            or reviewer.organization != context.organization
            or context.claim_id not in reviewer.claim_ids
            or proposal.action_kind not in reviewer.action_kinds
            or proposal.payout_amount > reviewer.payout_limit
        ):
            raise ReviewError("reviewer_forbidden")

    def review(self, thread_id: str, request_id: str, request: ReviewRequest) -> Disposition:
        if not request_id.strip():
            raise ReviewError("missing_request_id")
        if request.choice == "edit":
            raise ReviewError("edits_disabled")
        if request.choice not in ("approve", "reject") or request.payout_override is not None:
            raise ReviewError("invalid_choice")
        note = screen_claimant_text(request.note)
        if not note.allowed or note.codes:
            raise ReviewError("unsafe_note")

        with self._transaction() as tx:
            context = tx.lock_thread(thread_id)
            proposal = tx.proposal_for_run(context.run_id)
            if proposal is None:
                raise ReviewError("proposal_unavailable")
            self._authorize(request.reviewer_id, proposal)
            previous = tx.previous_review(thread_id, request_id)
            if previous is not None:
                original_request, disposition = previous
                if original_request != request:
                    raise ReviewError("review_request_conflict")
                return disposition

            if context.claim_version != request.expected_claim_version or (
                context.claim_version != proposal.context.claim_version
            ):
                raise ReviewError("stale_claim")
            if proposal.version != request.expected_proposal_version or (
                tx.current_proposal(context.claim_id) != proposal
            ):
                raise ReviewError("stale_proposal")
            if (
                context.state != "awaiting_approval"
                or context.fence != proposal.context.fence
                or tx.review_is_closed(context.claim_id, proposal.version)
            ):
                raise ReviewError("review_closed")
            approving = request.choice == "approve"
            disposition = Disposition(
                self._new_approval_id() if approving else None,
                context.claim_id, context.claim_version, proposal.version, proposal.action_hash,
                request.reviewer_id, self._clock() + self._approval_ttl if approving else None,
                request.choice,
            )
            tx.save_review(context, request_id, request, disposition)
            return disposition

    def _validate_approval_binding(
        self, context: ReviewContext, proposal: Proposal, approval: Disposition,
        approval_id: str, action_kind: str, expected_claim_id: str,
    ) -> None:
        if context.claim_id != expected_claim_id or approval.claim_id != expected_claim_id:
            raise ReviewError("claim_mismatch")
        if proposal.action_kind != action_kind:
            raise ReviewError("wrong_action")
        if (
            approval.approval_id != approval_id
            or approval.choice != "approve"
            or approval.proposal_version != proposal.version
            or approval.claim_version != proposal.context.claim_version
            or proposal.context.claim_id != expected_claim_id
            or proposal.context.run_id != context.run_id
            or proposal.context.organization != context.organization
            or approval.action_hash != proposal.action_hash
            or hashlib.sha256(proposal.frozen_action.encode("utf-8")).hexdigest() != approval.action_hash
        ):
            raise ReviewError("approval_revoked")
        self._authorize(approval.reviewer_id, proposal)

    def _validate_current_approval(
        self, tx: ReviewTransaction, context: ReviewContext, proposal: Proposal,
        approval: Disposition,
    ) -> None:
        if context.claim_version != approval.claim_version or context.run_claim_version != approval.claim_version:
            raise ReviewError("stale_claim")
        current = tx.current_proposal(context.claim_id)
        if current != proposal:
            raise ReviewError("stale_proposal")
        if context.state != "awaiting_approval" or context.fence != proposal.context.fence:
            raise ReviewError("approval_revoked")
        if approval.expires_at is None or approval.expires_at <= self._clock():
            raise ReviewError("approval_expired")

    def authorize(self, approval_id: str, action_kind: str, *, expected_claim_id: str) -> None:
        with self._transaction() as tx:
            context, proposal, approval = tx.lock_approval(approval_id, expected_claim_id)
            self._validate_approval_binding(context, proposal, approval, approval_id, action_kind, expected_claim_id)
            self._validate_current_approval(tx, context, proposal, approval)

    def commit(self, approval_id: str, action_kind: str, *, expected_claim_id: str) -> CommitReceipt:
        if action_kind != "record_decision":
            raise ReviewError("wrong_action")
        with self._transaction() as tx:
            context, proposal, approval = tx.lock_approval(approval_id, expected_claim_id)
            self._validate_approval_binding(context, proposal, approval, approval_id, action_kind, expected_claim_id)
            receipt = tx.receipt_for_approval(approval_id)
            if receipt is not None:
                return receipt
            self._validate_current_approval(tx, context, proposal, approval)
            return tx.record_outcome(context, proposal, approval)
