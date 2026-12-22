"""Private, scoped ClaimSense tools on FastMCP streamable HTTP."""

from __future__ import annotations

import hashlib
import json
import os
from functools import cache
from pathlib import Path
from typing import Protocol

import psycopg
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse

from backend.app.agent.rules import count_recent_claims
from backend.app.approval.postgres import PostgresApprovalBackend
from backend.app.approval.service import CommitReceipt as LedgerReceipt
from backend.app.approval.service import ReviewError
from backend.app.guards.guardrails import screen_claimant_text
from backend.app.persistence.runtime import production_mode, verify_runtime_dsn
from mcp_server.dispatch import DeliveryState, Dispatcher
from mcp_server.outbox import PostgresOutbox
from mcp_server.simulator import PayoutSimulator

CREDENTIALS = {
    "MCP_READ_TOKEN": "claims:read",
    "MCP_DECIDE_TOKEN": "claims:decide",
    "MCP_DOCUMENT_TOKEN": "claims:documents",
    "MCP_SIU_TOKEN": "claims:siu",
    "MCP_PAYOUT_TOKEN": "claims:payout",
}

CLAIM_FIELDS = (
    "claim_id", "product", "claim_type", "incident_date", "reported_date", "status",
    "claimed_amount", "documents_received",
)
POLICY_FIELDS = (
    "policy_number", "product", "inception_date", "expiry_date", "sum_insured",
    "deductible", "currency",
)


class CommitReceipt(BaseModel):
    outcome_id: str
    action_ids: list[str]


class PayoutDelivery(BaseModel):
    action_id: str
    delivery_state: DeliveryState


class ApprovalDenied(Exception):
    """Expected service denial with a machine-readable reason."""


class ApprovalService(Protocol):
    def commit(
        self, approval_id: str, action_kind: str, *, expected_claim_id: str,
    ) -> CommitReceipt | LedgerReceipt:
        """Enforce claim binding inside the 03B transaction."""
        ...

    def authorize(
        self, approval_id: str, action_kind: str, *, expected_claim_id: str,
    ) -> None: ...


class RuntimeTokens(TokenVerifier):
    def __init__(self, values: dict[str, str]) -> None:
        super().__init__()
        tokens = [values.get(variable, "") for variable in CREDENTIALS]
        if any(not token or any(char.isspace() for char in token) for token in tokens):
            raise ValueError("All MCP bearer credentials must be configured")
        if len(set(tokens)) != len(tokens):
            raise ValueError("MCP bearer credentials must be distinct")
        self._scopes = {values[variable]: scope for variable, scope in CREDENTIALS.items()}

    async def verify_token(self, token: str) -> AccessToken | None:
        scope = self._scopes.get(token)
        if scope is None:
            return None
        return AccessToken(token=token, client_id=scope, scopes=[scope])


def _error(code: str, *, retryable: bool = False) -> ToolError:
    return ToolError(json.dumps({"code": code, "retryable": retryable}))


def _require(scope: str) -> None:
    token = get_access_token()
    if token is None or scope not in token.scopes:
        raise _error("forbidden")


def _project(row: dict, fields: tuple[str, ...]) -> dict:
    return {key: row[key] for key in fields if key in row}


def _claim_allowed(claim_id: str, allowed: frozenset[str]) -> bool:
    for pattern in allowed:
        if pattern.endswith("*"):
            if claim_id.startswith(pattern[:-1]):
                return True
        elif claim_id == pattern:
            return True
    return False


def _claim_id_allowed_sql(allowed: frozenset[str]) -> tuple[str, list[str | list[str]]]:
    exact = sorted(p for p in allowed if "*" not in p)
    prefixes = sorted(p[:-1] for p in allowed if p.endswith("*"))
    clauses = []
    params: list[str | list[str]] = []
    if exact:
        clauses.append("claim_id = ANY(%s)")
        params.append(exact)
    for prefix in prefixes:
        clauses.append("claim_id LIKE %s")
        params.append(prefix + "%")
    return " OR ".join(clauses) if clauses else "FALSE", params


class ClaimEvidence:
    def __init__(self, data_dir: Path, allowed_claims: frozenset[str]):
        self.data_dir = data_dir
        self.allowed_claims = allowed_claims

    def rows(self, name: str) -> list[dict]:
        try:
            return json.loads((self.data_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise _error("evidence_unavailable", retryable=True) from exc

    def claim(self, claim_id: str) -> dict:
        if not _claim_allowed(claim_id, self.allowed_claims):
            raise _error("claim_unavailable")
        for row in self.rows("claims.json"):
            if row["claim_id"] == claim_id:
                return row
        raise _error("claim_unavailable")


    def open_claims(self) -> list[dict]:
        return [
            row for row in self.rows("claims.json")
            if _claim_allowed(row["claim_id"], self.allowed_claims) and row["status"] == "open"
        ]

    def all_claims(self) -> list[dict]:
        return [row for row in self.rows("claims.json") if _claim_allowed(row["claim_id"], self.allowed_claims)]

    def claim_status(self, claim_id: str) -> str:
        return str(self.claim(claim_id).get("status", "open"))

    def policies_for(self, policy_number: str) -> list[dict]:
        return [row for row in self.rows("policies.json") if row["policy_number"] == policy_number]

    def history_dates(self, customer_id: str) -> list[str]:
        return [row["date"] for row in self.rows("claim_history.json") if row["customer_id"] == customer_id]


class PostgresClaimEvidence(ClaimEvidence):
    """Read provisioned claim evidence with the separate read-only database login."""

    def __init__(self, data_dir: Path, allowed_claims: frozenset[str], dsn: str):
        super().__init__(data_dir, allowed_claims)
        self.dsn = dsn

    def claim(self, claim_id: str) -> dict:
        if not _claim_allowed(claim_id, self.allowed_claims):
            raise _error("claim_unavailable")
        with psycopg.connect(self.dsn, connect_timeout=5) as db:
            row = db.execute("SELECT payload FROM claims WHERE claim_id=%s", (claim_id,)).fetchone()
        if row is None:
            raise _error("claim_unavailable")
        return dict(row[0])

    def open_claims(self) -> list[dict]:
        clause, params = _claim_id_allowed_sql(self.allowed_claims)
        with psycopg.connect(self.dsn, connect_timeout=5) as db:
            rows = db.execute(
                f"SELECT payload FROM claims WHERE status='open' AND ({clause})",
                params,
            ).fetchall()
        return [dict(payload) for (payload,) in rows]

    def all_claims(self) -> list[dict]:
        clause, params = _claim_id_allowed_sql(self.allowed_claims)
        with psycopg.connect(self.dsn, connect_timeout=5) as db:
            rows = db.execute(f"SELECT payload, status FROM claims WHERE ({clause})", params).fetchall()
        return [{**dict(payload), "status": status} for payload, status in rows]

    def claim_status(self, claim_id: str) -> str:
        if not _claim_allowed(claim_id, self.allowed_claims):
            raise _error("claim_unavailable")
        with psycopg.connect(self.dsn, connect_timeout=5) as db:
            row = db.execute("SELECT status FROM claims WHERE claim_id=%s", (claim_id,)).fetchone()
        if row is None:
            raise _error("claim_unavailable")
        return str(row[0])

    def policies_for(self, policy_number: str) -> list[dict]:
        with psycopg.connect(self.dsn, connect_timeout=5) as db:
            return [dict(payload) for (payload,) in db.execute(
                "SELECT payload FROM policy_records WHERE policy_number=%s", (policy_number,),
            )]

    def history_dates(self, customer_id: str) -> list[str]:
        with psycopg.connect(self.dsn, connect_timeout=5) as db:
            return [day.isoformat() for (day,) in db.execute(
                "SELECT claim_date FROM claim_history WHERE customer_id=%s", (customer_id,),
            )]


def create_server(
    *, tokens: dict[str, str], evidence: ClaimEvidence,
    approvals: ApprovalService | None = None,
    outbox: PostgresOutbox | None = None, dispatcher: Dispatcher | None = None,
) -> FastMCP:
    mcp = FastMCP("claims-mcp", auth=RuntimeTokens(tokens), mask_error_details=True)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @mcp.tool
    def list_open_claims() -> list[dict]:
        """List open claims within the caller's authorized claim set."""
        _require("claims:read")
        return [
            _project(row, CLAIM_FIELDS)
            for row in evidence.open_claims()
        ]

    @mcp.tool
    def list_claims() -> list[dict]:
        """List claims within the caller's authorized claim set."""
        _require("claims:read")
        return [_project(row, CLAIM_FIELDS) for row in evidence.all_claims()]

    @mcp.tool
    def get_claim(claim_id: str) -> dict:
        """Return screened claim evidence."""
        _require("claims:read")
        row = evidence.claim(claim_id)
        statement = screen_claimant_text(row.get("claimant_statement", ""))
        if not statement.allowed:
            raise _error("claim_evidence_rejected")
        return {
            **_project(row, CLAIM_FIELDS),
            "status": evidence.claim_status(claim_id),
            "claim_version": hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest(),
            "claimant_statement": statement.text,
            "guard_codes": statement.codes,
            "vehicle": _project(row.get("vehicle") or {}, ("age_years",)),
            "estimate": _project(row.get("estimate") or {}, ("parts", "labour")),
            "items": [_project(item, ("category", "amount")) for item in row.get("items") or []],
            "trip": _project(row.get("trip") or {}, ("baggage_delay_hours",)),
        }

    @mcp.tool
    def get_policy(claim_id: str) -> dict:
        """Resolve the current policy through an authorized claim."""
        _require("claims:read")
        claim = evidence.claim(claim_id)
        for row in evidence.policies_for(claim["policy_number"]):
            product = row["product"]
            if row.get("customer_id") != claim["customer_id"] or product != claim.get("product"):
                break
            if product not in {"MOTOR", "HOME", "TRAVEL"}:
                break
            root = evidence.data_dir / "policy_wordings"
            try:
                product_wording = (root / f"{product}.md").read_text(encoding="utf-8")
                general_wording = (root / "GENERAL.md").read_text(encoding="utf-8")
                text = (product_wording + "\0" + general_wording).encode("utf-8")
            except (OSError, UnicodeError) as exc:
                raise _error("policy_wording_unavailable", retryable=True) from exc
            version = hashlib.sha256(text).hexdigest()
            if row.get("policy_version") != version:
                break
            return {
                **_project(row, POLICY_FIELDS),
                "claim_id": claim_id,
                "policy_version": version,
            }
        raise _error("policy_wording_unavailable")

    @mcp.tool
    def get_claim_history(claim_id: str) -> dict[str, int]:
        """Return the scoped prior-claim count for the GEN-3.1 review window."""
        _require("claims:read")
        claim = evidence.claim(claim_id)
        dates = evidence.history_dates(claim["customer_id"])
        return {"prior_claim_count": count_recent_claims(claim["incident_date"], dates)}

    def approval_service(approval_id: str) -> ApprovalService:
        if not approval_id.strip():
            raise _error("missing_approval")
        if approvals is None:
            raise _error("approval_service_unavailable", retryable=True)
        return approvals

    def approval_error(exc: ApprovalDenied | ReviewError) -> ToolError:
        code = str(exc)
        if code not in {
            "missing_approval", "approval_not_found", "claim_mismatch", "wrong_action",
            "stale_claim", "stale_proposal", "approval_expired", "approval_revoked",
            "reviewer_forbidden",
        }:
            code = "approval_denied"
        return _error(code)

    @mcp.tool
    def record_decision(claim_id: str, approval_id: str) -> CommitReceipt:
        """Commit a reviewed decision through the approval transaction."""
        _require("claims:decide")
        service = approval_service(approval_id)
        try:
            receipt = service.commit(approval_id, "record_decision", expected_claim_id=claim_id)
            return CommitReceipt(outcome_id=receipt.outcome_id, action_ids=list(receipt.action_ids))
        except (ApprovalDenied, ReviewError) as exc:
            raise approval_error(exc) from exc

    def reject_disabled_action(claim_id: str, approval_id: str, action_kind: str) -> None:
        service = approval_service(approval_id)
        try:
            service.authorize(approval_id, action_kind, expected_claim_id=claim_id)
        except (ApprovalDenied, ReviewError) as exc:
            raise approval_error(exc) from exc
        raise _error("policy_disabled")

    @mcp.tool
    def request_documents(claim_id: str, approval_id: str) -> None:
        """Document requests require a matching approval and enabled policy."""
        _require("claims:documents")
        reject_disabled_action(claim_id, approval_id, "request_documents")

    @mcp.tool
    def refer_to_siu(claim_id: str, approval_id: str) -> None:
        """SIU referrals require a matching approval and enabled policy."""
        _require("claims:siu")
        reject_disabled_action(claim_id, approval_id, "refer_to_siu")

    @mcp.tool
    def issue_payout(action_id: str, lease_epoch: int) -> PayoutDelivery:
        """Dispatch the approved payout intent under its active lease."""
        _require("claims:payout")
        if outbox is None or dispatcher is None:
            raise _error("payout_service_unavailable", retryable=True)
        payout = outbox.active_payout(action_id, lease_epoch)
        if payout is None:
            raise _error("intent_unavailable")
        state = dispatcher.deliver(payout)
        if state is None:
            raise _error("intent_unavailable")
        return PayoutDelivery(action_id=action_id, delivery_state=state)

    return mcp


@cache
def _runtime_app():
    data_dir = Path(os.environ.get("DATA_DIR", "./data"))
    allowed_claims = frozenset(value.strip() for value in os.environ.get("MCP_READ_CLAIM_IDS", "").split(",")
                               if value.strip())
    dsn = os.environ.get("DATABASE_URL")
    evidence: ClaimEvidence
    if production_mode():
        dsn = os.environ["DATABASE_URL"]
        evidence_dsn = os.environ["EVIDENCE_DATABASE_URL"]
        verify_runtime_dsn(dsn, "claimsense_decision_runtime")
        verify_runtime_dsn(evidence_dsn, "claimsense_evidence_runtime")
        evidence = PostgresClaimEvidence(data_dir, allowed_claims, evidence_dsn)
    else:
        evidence = ClaimEvidence(data_dir, allowed_claims)
    simulator_path = os.environ.get("MCP_PAYOUT_SIMULATOR_DB")
    outbox = dispatcher = None
    if dsn and simulator_path:
        outbox = PostgresOutbox(dsn)
        dispatcher = Dispatcher(outbox, PayoutSimulator(Path(simulator_path), outbox.active_payout))
    mcp = create_server(
        tokens=dict(os.environ), evidence=evidence, outbox=outbox,
        dispatcher=dispatcher, approvals=PostgresApprovalBackend(dsn) if dsn else None,
    )
    return mcp.http_app(path="/mcp", transport="streamable-http", stateless_http=True)


async def app(scope, receive, send):
    await _runtime_app()(scope, receive, send)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "8001")),
                lifespan="on")
