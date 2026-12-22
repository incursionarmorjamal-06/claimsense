"""App-owned JWT and reviewer registry boundary tests."""
from __future__ import annotations

import asyncio

import httpx
import jwt
import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import Request

from api.app.auth import AuthReviewer, hash_password, make_token, verify_password
from api.app.routes import triage


def reviewer() -> AuthReviewer:
    return AuthReviewer(
        reviewer_id="handler",
        organization="Aster",
        role="reviewer",
        enabled=True,
        claim_ids=frozenset({"CLM-1"}),
        action_kinds=frozenset({"record_decision"}),
        payout_limit=500000,
    )


def test_password_hash_round_trip_and_wrong_password():
    encoded = hash_password("correct horse battery")
    assert verify_password("correct horse battery", encoded)
    assert not verify_password("wrong password", encoded)


def test_jwt_contains_reviewer_scope_and_expires(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "x" * 48)
    monkeypatch.setenv("JWT_TTL_SECONDS", "60")
    token = make_token(reviewer())
    payload = jwt.decode(token, "x" * 48, algorithms=["HS256"])
    assert payload["sub"] == "handler"
    assert payload["org"] == "Aster"
    assert payload["claim_ids"] == ["CLM-1"]
    assert payload["action_kinds"] == ["record_decision"]
    assert payload["exp"] - payload["iat"] == 60


def test_short_jwt_secret_is_rejected(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "short")
    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "false")
    with pytest.raises(HTTPException) as exc:
        make_token(reviewer())
    assert exc.value.status_code == 500


def test_simulated_auth_is_disabled_by_default(monkeypatch):
    from api.app.auth import get_current_reviewer

    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("SIMULATED_AUTH_ENABLED", raising=False)
    request = Request({
        "type": "http",
        "headers": [(b"x-reviewer-id", b"handler")],
    })
    with pytest.raises(HTTPException) as exc:
        asyncio.run(get_current_reviewer(request))
    assert exc.value.status_code == 401


def test_empty_claim_scope_lists_nothing_and_denies_claim_and_triage_routes(monkeypatch):
    calls = []
    monkeypatch.setenv("CLAIMSENSE_PROFILE", "interactive")

    class ReadClient:
        async def call(self, tool, args=None):
            calls.append((tool, args))
            return [
                {"claim_id": "CLM-1", "product": "MOTOR", "claim_type": "collision",
                 "claimed_amount": 1000, "incident_date": "2026-01-01",
                 "reported_date": "2026-01-02", "status": "open"},
            ]

    async def current_reviewer(_request):
        return AuthReviewer(
            "handler", "Aster", "reviewer", True, frozenset(),
            frozenset({"record_decision"}), 500000,
        )

    monkeypatch.setattr(triage, "_mcp_read", ReadClient())
    monkeypatch.setattr(triage, "get_current_reviewer", current_reviewer)
    app = FastAPI()
    app.include_router(triage.router)

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            queue = await client.get("/claims")
            detail = await client.get("/claims/CLM-1")
            start = await client.post(
                "/claims/CLM-1/triage", headers={"Idempotency-Key": "scope-test"}
            )
            evaluation = await client.post("/claims/CLM-1/triage/run")
            monkeypatch.setenv("CLAIMSENSE_PROFILE", "evaluation")
            scoped_evaluation = await client.post("/claims/CLM-1/triage/run")
            return queue, detail, start, evaluation, scoped_evaluation

    queue, detail, start, evaluation, scoped_evaluation = asyncio.run(exercise())
    assert queue.status_code == 200 and queue.json() == []
    assert detail.status_code == 403
    assert start.status_code == 403
    assert evaluation.status_code == 404
    assert scoped_evaluation.status_code == 403
    assert calls == [("list_open_claims", None)]
