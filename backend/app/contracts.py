"""Shared contracts for ClaimSense. Frozen interface - changes need team agreement."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"]
FraudIndicator = Literal["a", "b", "c"]
TriageStatus = Literal[
    "awaiting_approval", "recorded", "rejected", "referred",
    "info_requested", "halted", "assessed",
]


class ClauseHit(BaseModel):
    clause_id: str            # e.g. "MOTOR-4.2"
    title: str
    text: str
    score: float
    policy_version: str | None = None
    content_hash: str | None = None


def search_clauses(query: str, product: str | None = None, k: int = 5) -> list[ClauseHit]:
    """Implemented by backend/app/retrieval. Kept here as the contract signature."""
    raise NotImplementedError


class TriageResult(BaseModel):
    claim_id: str
    claim_version: int | None = Field(default=None, gt=0, strict=True)
    run_id: str | None = None
    proposal_version: int | None = Field(default=None, gt=0, strict=True)
    action_id: str | None = None
    delivery_state: str | None = None
    decision: Decision
    payout_amount: int        # INR; 0 unless COVERED
    primary_clause: str
    cited_clauses: list[str]  # must all have been retrieved
    citation_snapshots: list[dict] = Field(default_factory=list)
    missing_documents: list[str] = []
    fraud_indicators: list[FraudIndicator] = []
    rationale: str            # plain English, no PII
    status: TriageStatus
    stop_reason: str | None = None
    thread_id: str
    tokens: int | None
    cost_usd: float | None
    usage_status: Literal["offline", "measured", "unknown"] = "unknown"
    latency_ms: int


class ApprovalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer_id: str = Field(min_length=1, max_length=128)
    choice: Literal["approve", "edit", "reject"]
    expected_claim_version: int = Field(gt=0, strict=True)
    expected_proposal_version: int = Field(gt=0, strict=True)
    note: str = ""
    payout_override: int | None = Field(default=None, ge=0, strict=True)


class GuardResult(BaseModel):
    allowed: bool
    text: str                 # redacted or cleaned text
    codes: list[str]          # e.g. ["pii_redacted", "injection_flagged"]


class ClaimSummary(BaseModel):
    claim_id: str
    product: str
    claim_type: str
    claimed_amount: int
    incident_date: str
    reported_date: str
    status: str


class AutoTriageIn(BaseModel):
    enabled: bool = Field(strict=True)


class ClaimRun(BaseModel):
    thread_id: str
    request_key: str


class ClaimDetail(ClaimSummary):
    latest_run: ClaimRun | None = None
    claim_version: int | None = Field(default=None, gt=0, strict=True)
    policy_number: str
    documents_received: list[str] = []
    claimant_statement: str = ""        # redacted before it leaves the API
    vehicle: dict | None = None
    estimate: dict | None = None
    items: list[dict] = []
    trip: dict | None = None
    policy: dict | None = None
