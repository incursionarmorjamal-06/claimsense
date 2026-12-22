import asyncio
import runpy

from starlette.requests import Request

from backend.app.auth import AuthReviewer
from backend.app.routes import triage


def test_evaluation_process_only_mounts_assessment_and_auth_routes(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("CLAIMSENSE_PROFILE", "evaluation")
    monkeypatch.setenv("CLAIMSENSE_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused:1/assessment")
    app = runpy.run_module("backend.app.main")["app"]

    with TestClient(app) as client:
        paths = client.get("/openapi.json").json()["paths"]
        assert "/claims/{claim_id}/triage/run" in paths
        assert "/auth/login" in paths
        assert not hasattr(app.state, "graph")
        for path in ("/claims/C1/triage", "/approvals/R1", "/runs/R1/cancel", "/admin/users"):
            assert client.post(path, json={}).status_code == 404


def test_claim_detail_resolves_policy_from_claim_id_and_screens_bindings(monkeypatch):
    calls = []

    class ReadClient:
        async def call(self, tool, arguments):
            calls.append((tool, arguments))
            if tool == "get_claim":
                return {
                    "claim_id": "C1",
                    "claim_version": "a" * 64,
                    "product": "MOTOR",
                    "claim_type": "collision",
                    "claimed_amount": 5000,
                    "incident_date": "2026-06-01",
                    "reported_date": "2026-06-02",
                    "status": "open",
                    "claimant_statement": "clean",
                    "documents_received": ["repair_estimate"],
                    "vehicle": {"age_years": 2},
                }
            if tool == "get_policy":
                return {
                    "claim_id": "C1",
                    "policy_number": "P1",
                    "product": "MOTOR",
                    "inception_date": "2026-01-01",
                    "expiry_date": "2026-12-31",
                    "sum_insured": 50000,
                    "deductible": 1000,
                }
            raise AssertionError(f"unexpected MCP tool: {tool}")

    monkeypatch.setattr(triage, "_mcp_read", ReadClient())
    async def contract_version(_claim_id, _fingerprint):
        return 7

    monkeypatch.setattr(triage, "_claim_contract_version", contract_version)

    async def display_claim_statuses(statuses):
        assert statuses == {"C1": "open"}
        return {"C1": "approval_required"}

    monkeypatch.setattr(triage, "_display_claim_statuses", display_claim_statuses)

    async def current_reviewer(_request):
        return AuthReviewer(
            "handler", "Aster", "reviewer", True, frozenset({"C1"}),
            frozenset({"record_decision"}), 500000,
        )

    monkeypatch.setattr(triage, "get_current_reviewer", current_reviewer)
    detail = asyncio.run(triage.get_claim("C1", Request({"type": "http", "headers": []})))

    assert calls == [
        ("get_claim", {"claim_id": "C1"}),
        ("get_policy", {"claim_id": "C1"}),
    ]
    assert detail.policy_number == "P1"
    assert detail.claim_version == 7
    assert detail.status == "approval_required"
    assert detail.policy == {
        "product": "MOTOR",
        "inception_date": "2026-01-01",
        "expiry_date": "2026-12-31",
        "sum_insured": 50000,
        "deductible": 1000,
    }


def test_production_configuration_rejects_simulated_auth_and_migrator(monkeypatch):
    import pytest

    from backend.app.main import _validate_production_api

    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "true")
    with pytest.raises(RuntimeError, match="authenticated reviewers"):
        _validate_production_api("unused")

    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "false")
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "unused")
    with pytest.raises(RuntimeError, match="outside the production API"):
        _validate_production_api("unused")


def test_production_configuration_rejects_plaintext_embedding_endpoint(monkeypatch):
    import pytest

    from backend.app.main import _validate_production_api

    for name in ("SIMULATED_AUTH_ENABLED", "AUTH_BOOTSTRAP_PASSWORD", "MIGRATION_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAIMSENSE_PROFILE", "interactive")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-key")
    monkeypatch.setenv("LLM_PROVIDER", "auto")
    monkeypatch.setenv("LLM_BASE_URL", "https://chat.example/v1")
    monkeypatch.setenv("EMBEDDING_MODEL", "text-embedding-3-small")
    monkeypatch.setenv("EMBEDDING_BASE_URL", "http://embedding.example/v1")
    with pytest.raises(RuntimeError, match="Production embeddings require an HTTPS"):
        _validate_production_api("unused")
