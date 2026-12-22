import asyncio

from api.app.routes import triage


def test_claim_detail_resolves_policy_from_claim_id_and_screens_bindings(monkeypatch):
    calls = []

    class ReadClient:
        async def call(self, tool, arguments):
            calls.append((tool, arguments))
            if tool == "get_claim":
                return {
                    "claim_id": "C1",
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

    detail = asyncio.run(triage.get_claim("C1"))

    assert calls == [
        ("get_claim", {"claim_id": "C1"}),
        ("get_policy", {"claim_id": "C1"}),
    ]
    assert detail.policy_number == "P1"
    assert detail.policy == {
        "product": "MOTOR",
        "inception_date": "2026-01-01",
        "expiry_date": "2026-12-31",
        "sum_insured": 50000,
        "deductible": 1000,
    }
