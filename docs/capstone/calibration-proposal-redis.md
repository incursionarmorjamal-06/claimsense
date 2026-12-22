# Proposed calibration change — Redis payout dispatch

**Status:** Approved by Jamal on 2026-12-22 as part of issue #24; the integrated
calibration in `calibration-proposal-integration.md` is authoritative.
**Baseline:** Approved calibration in `docs/capstone/templates/calibration.md`
and committed TDD 03C/07.
**Decision:** Promote only the optional Redis Streams payout-dispatch
transport from stretch into issue #24. TDD-09 records the approved design;
implementation and recovery checks remain in progress.

## Change from the approved calibration

The approved scope already includes PostgreSQL payout intents, a transactional
outbox, lease fencing, simulator reconciliation, and TDD-08 privacy-minimized
Langfuse traces/scores. Redis Streams, multi-replica API execution, shared
caching, and the full VM recovery drill are stretch. This proposal promotes
only Redis transport for the existing MCP payout dispatcher. It does not alter
BRD business rules, scoring targets, approval policy, or the system of record.
FastAPI/LangGraph start/resume queuing and multi-replica workflow execution
remain stretch.

## Specialist-group guidance delta

| Group | Proposed guidance | Inputs and evidence | Checks, dependencies and gaps |
| --- | --- | --- | --- |
| Brief and product | Preserve the approved claim-handler journey and scorecard. Treat Redis as an optional implementation of existing payout delivery, not a new product requirement or scorecard claim. | Approved BRD, calibration, TDD 03C and 07; issue #24. | No business-rule or user-contract change. Confirm the schedule can absorb queue recovery verification; original organizer source files remain unavailable in this checkout. |
| Architecture and design | PostgreSQL remains authoritative for payout intent, lease, retry, receipt and audit. Redis transports only `{action_id, lease_epoch}` to MCP `issue_payout`. Do not queue workflow start/resume or add cache scope. | Draft TDD 09, TDD 03C and current outbox/MCP contracts. | Jamal approval of TDD 09 is required. Must define publish ambiguity, Redis outage, stale-epoch acknowledgment and worker recovery. |
| Implementation | Limit changes to the dispatcher/stream adapter, Compose dispatch profile, locked MCP dependency, and focused tests/docs. Preserve MCP scope checks, lease fencing, action-id idempotency and direct PostgreSQL reconciliation. | Approved TDD 09, existing `mcp_server/worker.py`, `redis_queue.py`, outbox and simulator. | No source change until TDD approval. Add worker-level tests; current wrapper tests alone are insufficient. Keep the queue network private and Redis persistence configured. |
| Evaluation and safety | Keep the queue payload free of amount, destination, claim/person data, approvals and free text. Treat MCP errors and ambiguous calls as failures requiring authoritative reconciliation, not success. | Canary fixtures, outbox records, MCP tool results and simulator state. | Prove crash-before-ack, duplicate delivery, stale lease, concurrent consumers, Redis outage/restart and one-effect idempotency. Do not claim a throughput gain without measurement. |
| Delivery and presentation | Keep the dispatch profile optional; default startup/readiness must not require Redis. Separate the queue Redis from Langfuse Redis; persist AOF on a volume with `noeviction`, no published port, and dispatch-only network. | Compose config/smoke, worker recovery evidence, issue #24 handoff. | Run a Redis-enabled recovery check and existing clean-clone/CI checks. Do not displace committed golden-set, safety, or release evidence; if constrained, Redis remains stretch. |

## Approval boundary

This proposal and draft TDD 09 are not implementation approval. Do not treat
uncommitted Redis source changes as reviewed or approved. Adopt the calibration
and update issue #24 only after Jamal approves the exact technical design.
