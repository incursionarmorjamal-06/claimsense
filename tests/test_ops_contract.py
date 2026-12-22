import asyncio

from starlette.requests import Request

from api.app.auth import AuthReviewer
from api.app.routes import triage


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
    assert detail.policy == {
        "product": "MOTOR",
        "inception_date": "2026-01-01",
        "expiry_date": "2026-12-31",
        "sum_insured": 50000,
        "deductible": 1000,
    }
