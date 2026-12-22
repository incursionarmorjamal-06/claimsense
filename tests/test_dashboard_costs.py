import asyncio
from unittest.mock import AsyncMock

from backend.app.routes.dashboards import _cost_metrics


def test_average_includes_pre_request_stops_and_excludes_missing_costs():
    db = AsyncMock()
    db.execute.return_value.fetchall = AsyncMock(return_value=[
        ({"usage_status": "measured", "cost_usd": 0.02, "tokens": 100},),
        ({"usage_status": "offline", "cost_usd": 0, "tokens": 0},),
        ({"status": "halted", "stop_reason": "cost_budget_exceeded", "usage_status": "unknown"},),
        ({"status": "halted", "stop_reason": "timeout", "usage_status": "unknown"},),
        ({"usage_status": "measured", "tokens": 50},),
        ({},),
    ])

    metrics = asyncio.run(_cost_metrics(db))

    assert metrics["assessed_runs"] == 6
    assert metrics["runs_with_cost"] == 3
    assert metrics["total_cost_usd"] == 0.02
    assert metrics["avg_cost_usd"] == 0.006667
    assert metrics["total_tokens"] == 150


def test_average_is_absent_when_no_run_cost_can_be_accounted_for():
    db = AsyncMock()
    db.execute.return_value.fetchall = AsyncMock(return_value=[({"usage_status": "unknown"},)])

    metrics = asyncio.run(_cost_metrics(db))

    assert metrics["runs_with_cost"] == 0
    assert metrics["avg_cost_usd"] is None
