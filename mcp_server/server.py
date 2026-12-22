"""Private, scoped ClaimSense tools on FastMCP streamable HTTP."""

from __future__ import annotations

import hashlib
import json
import os
from functools import cache
from pathlib import Path
from typing import Protocol

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse

from api.app.agent.rules import count_recent_claims
from api.app.guards.guardrails import screen_claimant_text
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
    ) -> CommitReceipt:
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
        if claim_id not in self.allowed_claims:
            raise _error("claim_unavailable")
        for row in self.rows("claims.json"):
            if row["claim_id"] == claim_id:
                return row
        raise _error("claim_unavailable")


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
            for row in evidence.rows("claims.json")
            if row["claim_id"] in evidence.allowed_claims and row["status"] == "open"
        ]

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
        for row in evidence.rows("policies.json"):
            if row["policy_number"] != claim["policy_number"]:
                continue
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
        dates = (row["date"] for row in evidence.rows("claim_history.json")
                 if row["customer_id"] == claim["customer_id"])
        return {"prior_claim_count": count_recent_claims(claim["incident_date"], dates)}

    def approval_service(approval_id: str) -> ApprovalService:
        if not approval_id.strip():
            raise _error("missing_approval")
        if approvals is None:
            raise _error("approval_service_unavailable", retryable=True)
        return approvals

    def approval_error(exc: ApprovalDenied) -> ToolError:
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
            return service.commit(approval_id, "record_decision", expected_claim_id=claim_id)
        except ApprovalDenied as exc:
            raise approval_error(exc) from exc

    def reject_disabled_action(claim_id: str, approval_id: str, action_kind: str) -> None:
        service = approval_service(approval_id)
        try:
            service.authorize(approval_id, action_kind, expected_claim_id=claim_id)
        except ApprovalDenied as exc:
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
    evidence = ClaimEvidence(
        Path(os.environ.get("DATA_DIR", "./data")),
        frozenset(value.strip() for value in os.environ.get("MCP_READ_CLAIM_IDS", "").split(",")
                  if value.strip()),
    )
    dsn = os.environ.get("DATABASE_URL")
    simulator_path = os.environ.get("MCP_PAYOUT_SIMULATOR_DB")
    outbox = dispatcher = None
    if dsn and simulator_path:
        outbox = PostgresOutbox(dsn)
        dispatcher = Dispatcher(outbox, PayoutSimulator(Path(simulator_path), outbox.active_payout))
    mcp = create_server(
        tokens=dict(os.environ), evidence=evidence, outbox=outbox,
        dispatcher=dispatcher,
    )
    return mcp.http_app(path="/mcp", transport="streamable-http", stateless_http=True)


async def app(scope, receive, send):
    await _runtime_app()(scope, receive, send)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "8001")),
                lifespan="on")
