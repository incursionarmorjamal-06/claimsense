from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from threading import Barrier, Lock

import pytest

from api.app.approval.service import (
    ApprovalService,
    ReviewContext,
    ReviewError,
    ReviewRequest,
    Reviewer,
)
from api.app.contracts import ClauseHit, TriageResult


NOW = datetime(2026, 12, 22, tzinfo=UTC)


class TransactionDouble:
    def __init__(self):
        self.run = ReviewContext("C42", "aster", 7, 7, "r1", "t1", "running", 1)
        self.proposal = None
        self.events = []
        self.reviews = {}
        self.lock = Lock()

    @contextmanager
    def transaction(self):
        with self.lock:
            before = self.run, self.proposal, self.events.copy(), self.reviews.copy()
            try:
                yield self
            except Exception:
                self.run, self.proposal, self.events, self.reviews = before
                raise

    def lock_run(self, run_id, fence):
        if (run_id, fence) != (self.run.run_id, self.run.fence):
            raise ReviewError("stale_run")
        return self.run

    def lock_thread(self, thread_id):
        if thread_id != self.run.thread_id:
            raise ReviewError("unknown_thread")
        return self.run

    def proposal_for_run(self, run_id):
        if self.proposal is not None and self.proposal.context.run_id == run_id:
            return self.proposal

    def current_proposal(self, claim_id):
        if self.proposal is not None and self.proposal.context.claim_id == claim_id:
            return self.proposal

    def next_proposal_version(self, claim_id):
        current = self.current_proposal(claim_id)
        return current.version + 1 if current else 1

    def save_proposal_and_event(self, proposal):
        self.proposal = proposal
        self.run = replace(self.run, state="awaiting_approval")
        self.events.append(("approval_required", proposal.version))

    def previous_review(self, thread_id, request_id):
        return self.reviews.get((thread_id, request_id))

    def review_is_closed(self, claim_id, proposal_version):
        return any(
            (disposition.claim_id, disposition.proposal_version) == (claim_id, proposal_version)
            for _, disposition in self.reviews.values()
        )

    def save_review(self, context, request_id, request, disposition):
        self.reviews[context.thread_id, request_id] = request, disposition
        if disposition.choice == "reject":
            self.run = replace(context, state="rejected")


@pytest.fixture
def setup():
    examples = Path(__file__).parents[1] / "docs/capstone/tdd/examples.json"
    result = json.loads(examples.read_text())["result"]
    store = TransactionDouble()
    reviewers = {
        "reviewer-1": Reviewer(
            "aster", "reviewer", True, frozenset({"C42"}), frozenset({"record_decision"}), 5000
        ),
    }
    service = ApprovalService(store.transaction, reviewers, lambda: NOW, timedelta(minutes=5), lambda: "a1")
    triage = TriageResult.model_validate(result)
    citations = [ClauseHit.model_validate(item) for item in result["citation_snapshots"]]
    return store, reviewers, service, triage, citations


def test_publish_retry_and_conflict(setup):
    store, _, service, result, citations = setup
    proposal = service.save_proposal("r1", 7, result, citations, fence=1)
    assert proposal == service.save_proposal("r1", 7, result, citations, fence=1)
    changed = result.model_copy(update={"payout_amount": 4000})
    with pytest.raises(ReviewError, match="proposal_conflict"):
        service.save_proposal("r1", 7, changed, citations, fence=1)
    assert store.events == [("approval_required", 1)]
    assert json.loads(proposal.frozen_action)["evidence"][0]["content_hash"] == citations[0].content_hash
    assert json.loads(proposal.frozen_result)["citation_snapshots"][0]["text"] == citations[0].text


def test_publish_rolls_back_when_event_write_fails(setup, monkeypatch):
    store, _, service, result, citations = setup

    def fail_after_insert(proposal):
        store.proposal = proposal
        raise RuntimeError("event write failed")

    with monkeypatch.context() as patch:
        patch.setattr(store, "save_proposal_and_event", fail_after_insert)
        with pytest.raises(RuntimeError, match="event write failed"):
            service.save_proposal("r1", 7, result, citations, fence=1)
    assert store.proposal is None
    assert store.run.state == "running"
    assert not store.events
    assert service.save_proposal("r1", 7, result, citations, fence=1).version == 1


@pytest.mark.parametrize("field,value", [
    ("enabled", False), ("organization", "other"), ("role", "reader"),
    ("claim_ids", frozenset()), ("action_kinds", frozenset()), ("payout_limit", 4999),
])
def test_reviewer_scope_denies_without_writing(setup, field, value):
    store, reviewers, service, result, citations = setup
    service.save_proposal("r1", 7, result, citations, fence=1)
    reviewers["reviewer-1"] = replace(reviewers["reviewer-1"], **{field: value})
    with pytest.raises(ReviewError, match="reviewer_forbidden"):
        service.review("t1", "req", ReviewRequest("reviewer-1", "approve", 7, 1))
    assert not store.reviews
    assert store.run.state == "awaiting_approval"


def test_review_binds_and_replays_only_identical_requests(setup):
    store, _, service, result, citations = setup
    proposal = service.save_proposal("r1", 7, result, citations, fence=1)
    request = ReviewRequest("reviewer-1", "approve", 7, 1)
    with pytest.raises(ReviewError, match="stale_proposal"):
        service.review("t1", "stale", replace(request, expected_proposal_version=2))
    with pytest.raises(ReviewError, match="stale_claim"):
        service.review("t1", "stale", replace(request, expected_claim_version=6))
    assert not store.reviews
    disposition = service.review("t1", "req", request)
    assert disposition.approval_id == "a1"
    assert (disposition.claim_id, disposition.claim_version, disposition.proposal_version) == ("C42", 7, 1)
    assert disposition.action_hash == proposal.action_hash
    assert disposition.reviewer_id == request.reviewer_id
    assert disposition.expires_at == NOW + timedelta(minutes=5)
    assert service.review("t1", "req", request) == disposition
    with pytest.raises(ReviewError, match="review_request_conflict"):
        service.review("t1", "req", replace(request, choice="reject"))
    with pytest.raises(ReviewError, match="review_closed"):
        service.review("t1", "second", request)
    assert len(store.reviews) == 1


@pytest.mark.parametrize("competing_choice,expected", [("reject", "review_closed"), ("edit", "edits_disabled")])
def test_concurrent_choices_leave_one_disposition(setup, competing_choice, expected):
    store, _, service, result, citations = setup
    service.save_proposal("r1", 7, result, citations, fence=1)
    barrier = Barrier(2)
    request = ReviewRequest("reviewer-1", "approve", 7, 1)

    def submit(choice):
        barrier.wait(timeout=5)
        candidate = replace(request, choice=choice)
        try:
            return service.review("t1", choice, candidate).choice
        except ReviewError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        approved, competing = pool.map(submit, ("approve", competing_choice))
    assert expected in (approved, competing)
    assert len(store.reviews) == 1
    if competing_choice == "edit":
        assert approved == "approve"
    elif competing == "reject":
        assert store.run.state == "rejected"
