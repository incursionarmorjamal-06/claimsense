import asyncio
import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from backend.app.agent import graph


@pytest.mark.parametrize("invalid_field", [None, "unknown_nested_field", "policy_scope", "vehicle_age"])
def test_graph_screens_evidence_before_checkpoint_or_assessment(monkeypatch, invalid_field):
    data_dir = Path(graph.DATA_DIR)
    claims = json.loads((data_dir / "claims.json").read_text())
    policies = json.loads((data_dir / "policies.json").read_text())
    claim = next(row for row in claims if row["product"] == "MOTOR" and row["claim_type"] == "collision")
    policy = next(row for row in policies if row["policy_number"] == claim["policy_number"])
    policy["claim_id"] = claim["claim_id"]
    claim["reported_date"] = "2026-07-15"
    claim["incident_date"] = "2026-06-01"
    claim["claimant_statement"] = "For details call +91 9876543210."
    claim["vehicle"]["registration"] = "VEHICLE-CANARY"
    if invalid_field == "unknown_nested_field":
        claim["vehicle"]["unknown"] = "UNSAFE-FIELD-CANARY"
    elif invalid_field == "policy_scope":
        policy.pop("policy_number")
    elif invalid_field == "vehicle_age":
        claim["vehicle"].pop("age_years")
    mcp_claim = {key: value for key, value in claim.items()
                 if key not in {"policy_number", "customer_id"}}
    mcp_policy = {key: value for key, value in policy.items() if key != "customer_id"}

    tools = []
    model_inputs = []

    async def call(self, tool, args=None):
        tools.append(tool)
        return {
            "get_claim": mcp_claim,
            "get_policy": mcp_policy,
            "get_claim_history": {"prior_claim_count": 3},
        }[tool]

    original_assess = graph.llm.assess

    async def capture_assessment(screened_input, ranked_hits, budget=None, **kwargs):
        model_inputs.append((screened_input, ranked_hits))
        kwargs["provider"] = "offline"
        return await original_assess(
            screened_input, ranked_hits, budget=budget, **kwargs
        )

    monkeypatch.setattr(graph.McpClient, "call", call)
    monkeypatch.setattr(graph.llm, "API_KEY", "")
    monkeypatch.setattr(graph.llm, "assess", capture_assessment)

    async def run():
        workflow = graph.build_graph(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "test-evidence"}}
        state = await workflow.ainvoke({
            "claim_id": claim["claim_id"],
            "history": [{"date": "2025-01-01", "claim_id": "HISTORY-CANARY"}],
        }, config)
        checkpoints = [snapshot.values async for snapshot in workflow.aget_state_history(config)]
        return state, checkpoints

    state, checkpoints = asyncio.run(run())
    assert tools == ["get_claim", "get_policy", "get_claim_history"]
    if invalid_field:
        assert state["stop_reason"] == "unsafe_evidence"
        assert state["guard_codes"] == ["unsafe_evidence"]
        assert "claim" not in state
        assert not model_inputs
    else:
        assert state["decision"] == "REFER_SIU"
        assert {"b", "c"} <= set(state["fraud_indicators"])
        assert state["prior_claim_count"] == 3
        assert "[PHONE]" in state["redacted_statement"]
        assert model_inputs

    updated_checkpoints = [
        snapshot for snapshot in checkpoints if snapshot.get("steps", 0) > 0
    ]
    assert not state.get("history")
    assert all(not snapshot.get("history") for snapshot in updated_checkpoints)
    observed = repr((state, updated_checkpoints, model_inputs))
    for canary in ("9876543210", "VEHICLE-CANARY", "HISTORY-CANARY", "UNSAFE-FIELD-CANARY",
                   claim["customer_id"], claim["policy_number"]):
        assert canary not in observed
