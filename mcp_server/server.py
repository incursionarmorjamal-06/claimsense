"""claims-mcp: read/write tools over DATA_DIR for the ClaimSense copilot.

Scopes (bearer tokens, least privilege):
  read token   -> claims:read, policies:read
  decide token -> claims:decide   (held only by the agent's act node)

Approved decisions and simulated payout intents commit together in PostgreSQL.
"""
from __future__ import annotations

import hashlib
import json
import os
from contextvars import ContextVar
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
MCP_READ_TOKEN = os.environ.get("MCP_READ_TOKEN", "dev-read-token")
MCP_DECIDE_TOKEN = os.environ.get("MCP_DECIDE_TOKEN", "dev-decide-token")
if MCP_READ_TOKEN == MCP_DECIDE_TOKEN:
    raise ValueError("MCP tokens must differ")
MCP_PORT = int(os.environ.get("MCP_PORT", "8001"))

# token -> scopes
TOKENS: dict[str, set[str]] = {
    MCP_READ_TOKEN: {"claims:read", "policies:read"},
    MCP_DECIDE_TOKEN: {"claims:decide"},
}

_scopes: ContextVar[set[str]] = ContextVar("mcp_scopes", default=set())


class TokenAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path in ("/health",):
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        scopes = TOKENS.get(token)
        if scopes is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        token_scopes = _scopes.set(scopes)
        try:
            return await call_next(request)
        finally:
            _scopes.reset(token_scopes)


mcp = FastMCP("claims-mcp")


def _require(*scopes: str) -> None:
    have = _scopes.get()
    missing = [s for s in scopes if s not in have]
    if missing:
        raise ToolError(f"forbidden: missing scope(s) {', '.join(missing)}")


def _load(name: str):
    path = DATA_DIR / name
    if not path.exists():
        raise ToolError(f"data file missing: {name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _find(rows: list[dict], key: str, value: str) -> dict:
    for row in rows:
        if row.get(key) == value:
            return row
    raise ToolError(f"not found: {key}={value}")


def _version(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


# ----------------------------- read tools -----------------------------

@mcp.tool
def list_open_claims() -> list[dict]:
    """Summaries of all open claims."""
    _require("claims:read")
    out = []
    for c in _load("claims.json"):
        if c.get("status") == "open":
            out.append({k: c.get(k) for k in
                        ("claim_id", "policy_number", "customer_id", "product", "claim_type",
                         "incident_date", "reported_date", "claimed_amount", "status")})
    return out


@mcp.tool
def get_claim(claim_id: str) -> dict:
    """One claim including the untrusted claimant_statement."""
    _require("claims:read")
    row = _find(_load("claims.json"), "claim_id", claim_id)
    return {**row, "claim_version": _version(row)}


@mcp.tool
def get_policy(policy_number: str) -> dict:
    """Policy period, sum insured and deductible."""
    _require("policies:read")
    row = _find(_load("policies.json"), "policy_number", policy_number)
    root = DATA_DIR / "policy_wordings"
    text = (root / f"{row['product']}.md").read_bytes() + b"\0" + (root / "GENERAL.md").read_bytes()
    current_version = hashlib.sha256(text).hexdigest()
    if row.get("policy_version", current_version) != current_version:
        raise ToolError("policy_wording_unavailable")
    return {**row, "policy_version": current_version}


@mcp.tool
def get_claim_history(customer_id: str, before_date: str) -> list[dict]:
    """Prior claims for a customer dated before before_date (fraud indicator b)."""
    _require("claims:read")
    return [h for h in _load("claim_history.json")
            if h.get("customer_id") == customer_id and h.get("date", "") < before_date]


# ----------------------------- write tools -----------------------------

@mcp.tool
def request_documents(claim_id: str, documents: list[str], idempotency_key: str) -> dict:
    """NEEDS_INFO outcome: request missing documents."""
    raise ToolError("policy_disabled")


@mcp.tool
def refer_to_siu(claim_id: str, indicators: list[str], idempotency_key: str) -> dict:
    """SIU writes are disabled pending approval policy."""
    raise ToolError("policy_disabled")


@mcp.tool
def record_decision(claim_id: str, claim_version: str, decision: str, primary_clause: str,
                    payout_amount: int, approved_by: str, idempotency_key: str) -> dict:
    """Atomically record a decision and any simulated payout intent."""
    _require("claims:decide")
    if (decision not in ("COVERED", "NOT_COVERED") or payout_amount < 0
            or (decision == "NOT_COVERED" and payout_amount) or not idempotency_key):
        raise ToolError("invalid_decision")
    claim = _find(_load("claims.json"), "claim_id", claim_id)
    if _version(claim) != claim_version:
        raise ToolError("stale_claim")
    payload = {"claim_id": claim_id, "claim_version": claim_version, "decision": decision,
               "primary_clause": primary_clause, "payout_amount": payout_amount,
               "approved_by": approved_by}
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        inserted = db.execute(
            """INSERT INTO outcomes (action_id, claim_id, claim_version, payload)
               VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING action_id""",
            (idempotency_key, claim_id, claim_version, Jsonb(payload))).fetchone()
        if not inserted:
            previous = db.execute("SELECT payload FROM outcomes WHERE action_id=%s",
                                  (idempotency_key,)).fetchone()
            if previous is None:
                raise ToolError("outcome_already_recorded")
            if previous[0] != payload:
                raise ToolError("idempotency_conflict")
            return {"action_id": idempotency_key, "duplicate": True}
        if payout_amount:
            db.execute("INSERT INTO payout_intents VALUES (%s,%s,'PENDING')",
                       (idempotency_key, payout_amount))
    return {"action_id": idempotency_key, "duplicate": False}


@mcp.tool
def issue_payout(claim_id: str, amount: int, approved_by: str, idempotency_key: str) -> dict:
    """Payouts are recorded as intents by the decision transaction."""
    raise ToolError("direct_payout_disabled")


def health_app():
    """Tiny ASGI wrapper exposing /health plus the MCP streamable-http app."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    mcp_app = mcp.http_app(path="/mcp", transport="streamable-http")

    async def health(request):
        return JSONResponse({"status": "ok", "data_dir": str(DATA_DIR)})

    outer = Starlette(routes=[Route("/health", health), *mcp_app.routes],
                      lifespan=mcp_app.lifespan)
    outer.add_middleware(TokenAuthMiddleware)
    return outer


app = health_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=MCP_PORT)
