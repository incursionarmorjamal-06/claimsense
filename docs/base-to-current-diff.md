# ClaimSense | Initial release to PR #25

| Reference | Revision |
| --- | --- |
| Organizer starting point | *ClaimSense Hackathon — brief, starting architecture and evaluation guide*, 21–22 December 2026. Pages 5–9 define the starting architecture and contracts. Page 1 confirms that teams received a design and data generator and wrote their own implementation. |
| Git base | `8d5b16c` — Initial ClaimSense release, the first implementation and the baseline named in the architecture review. |
| Current snapshot | `3ca344c633aeebc2d7d0943994cbade41bc86336` — `main`, merge of PR #25 on 22 December 2026. |
| Tracked diff | **142 files changed**, 19,685 insertions and 1,048 deletions, including documentation, tests and dependency locks. |

The core design carries forward from the brief and the first release. One LangGraph workflow handles triage, code owns fraud rules and payout arithmetic, the model handles free-text assessment, and a human reviews coverage outcomes before they can be recorded. The largest changes are scoped policy retrieval, versioned proposals, and persistence designed to survive disconnects and retries. Retrieval shows a measured improvement. The browser-to-MCP approval handoff still has a contract mismatch at this revision.

## What changed, why we chose it, and what improved

| Area | First implementation → current code | Why we chose it and what improved |
| --- | --- | --- |
| Workflow and model | One structured call with offline fallback and rule reconciliation → budgeted async model adapter, screened model inputs, explicit citation and output gates, and deterministic settlement with half-up rupee rounding. | The brief assigns payout and rule precedence to code and leaves judgment about exclusions to the assessor. Guard and budget failures now have explicit stop routes. Usage fields can distinguish measured provider usage from unavailable usage. The adapter currently uses explicit assessment validation. The Pydantic source-of-truth design is approved guidance with separate acceptance criteria. [Workflow](../backend/app/agent/graph.py) · [Model adapter](../backend/app/agent/llm.py) · [Decisions](decisions.md) · [Pydantic calibration](capstone/calibration.md) |
| Policy retrieval | Product and GENERAL clauses ranked with BM25 → active policy revision and effective-date scoping, a ranked list plus a full applicable clause map, and clause revision and content hashes. The PostgreSQL store uses pgvector; the ranker uses deterministic, key-free hashed text vectors. | A handler should see the wording that applied to that claim. Keeping the full applicable map lets a valid rule cite a clause outside the display's top five. The retrieval benchmark moved from **47.5% to 60.0%** top-five deciding-clause recall. [Retrieval design](capstone/tdd/02-retrieval.md) · [Retrieval code](../backend/app/retrieval/service.py) · [Benchmark](../tests/test_retrieval_eval.py) |
| Persistence and streaming | SQLite checkpoint and live SSE → PostgreSQL checkpoints, durable events, run leases, reconnect using `Last-Event-ID`, and an authorized snapshot path. | A browser disconnect or process restart should preserve the proposal and its progress. Durable cursors let the browser recover its place, and lease fencing is designed to prevent a stale runner from updating a recovered run. Local database integration checks were skipped. [Persistence design](capstone/tdd/03-persistence-mcp.md) · [Run repository](../backend/app/persistence/runs.py) · [HTTP and replay](../backend/app/routes/triage.py) |
| Reviewer and proposal | Reviewer name supplied in the approval request → app-owned demo sign-in with signed, expiring tokens and a current database reviewer record. Approval requests carry integer claim and proposal versions, and the handler UI reviews a new proposal after a payout edit. | The approval should come from a known reviewer and apply to the version the reviewer saw. Role, claim scope and payout limits can be enforced at the request boundary. This is a capstone extension beyond the brief's simple handler-name setup on page 2. [Auth design](capstone/tdd/10-app-owned-auth-contracts.md) · [Auth implementation](../backend/app/auth.py) · [Approval route](../backend/app/routes/triage.py) |
| MCP and payouts | Separate decide and payout calls with file-based JSONL deduplication → typed tools and narrower scopes, an approval service that records the outcome, audit record and payout intent in one database transaction, and a separate simulated-payout dispatcher. Redis Streams is optional; PostgreSQL holds authoritative payout state. | A handler can record a decision even when simulated delivery needs reconciliation. The durable intent and delivery receipt give retries a stable reference and make ambiguous delivery visible. The commit service and dispatcher exist, with the browser-to-MCP gap documented below. [Approval design](capstone/tdd/03b-approval.md) · [MCP delivery](capstone/tdd/03c-mcp-delivery.md) · [Redis design](capstone/tdd/09-redis-payout-dispatch.md) · [Approval service](../backend/app/approval/service.py) |
| Handler UI | Basic React queue, stream and approval card under `web/` → `frontend/` with sign-in, claim navigation, evidence and payout views, review/edit/reject, cancel and replay recovery. | A handler needs enough context to review the exact proposal and recover their place when connectivity changes. The current frontend has automated coverage for browser and API-client behavior. [Handler browser design](capstone/tdd/04b-browser.md) · [UI](../frontend/src/App.tsx) · [Frontend tests](../frontend/tests/) |
| Privacy and guardrails | Statement redaction and injection flags → screened evidence before durable graph state and model use, narrower runtime data mounts, and allowlisted observability fields. | Screening before storage protects later consumers of checkpoints and events. Compose bootstrap separates customer records and evaluation labels from runtime data. End-to-end PII canaries across the model, SSE, logs and trace exports are still open. [Guard design](capstone/tdd/06-safety.md) · [Guard implementation](../backend/app/guards/guardrails.py) · [Red-team evidence](redteam.md) |
| Evaluation | Offline report and early scorer → read-only evaluation graph, explicit failure handling, exact primary-clause comparison, citation revision/hash checks, and separate referral and fraud-indicator metrics. | The harness can score recommendations without committing an action. Stricter scoring exposes cases that the original metrics could count as successes. [Evaluation design](capstone/tdd/05-evaluation.md) · [Harness](../eval/harness.py) · [Evaluation report](eval_report.md) |
| Release and operations | Basic Compose and test setup → locked Python workspace, migrations and data bootstrap, private service networking, health checks, CI quality/coverage jobs and optional self-hosted Langfuse. | Pinned dependencies and gated bootstrap make clean starts easier to reproduce. Health, metrics and a documented rollback sequence give operators a way to inspect readiness and preserve payout state during recovery. The optional tracing profile adds infrastructure and local resource requirements. [Setup](../SETUP.md) · [Operations](ops.md) · [CI configuration](../.github/workflows/ci.yml) |

## Measured results and evidence limits

| Check | Result | Scope |
| --- | --- | --- |
| Top-five deciding-clause recall | BM25 **19/40 (47.5%)** → scoped ranking **24/40 (60.0%)**, up **12.5 percentage points**. | Same frozen queries and generated seed-7 corpus. The benchmark uses the local corpus store and a fixed query template. It measures ranking, not end-to-end triage or pgvector performance. [Benchmark](../tests/test_retrieval_eval.py) |
| Deciding clause appears somewhere in the scoped map | **40/40 (100%)**. | The test's full-map metric measures availability of the expected clause. It does not measure agreement with the citations in actual model responses. [Benchmark](../tests/test_retrieval_eval.py) |
| Historical offline triage | **22 cases**, 100% on the metrics defined by the original scorer. | The comparison used a local baseline JSON and the 22-row golden set. A current run on identical cases with the revised scorer, an organizer unseen-seed result and a live-provider cost/latency report were not available for this comparison. [Baseline review](architecture-review.md) · [Evaluation report](eval_report.md) |
| Current Python checks | **152 passed, 32 skipped**, with one upstream Authlib deprecation warning. Ruff and mypy passed. | Run for this report. Skips cover PostgreSQL/pgvector integration and a Compose smoke test. Docker socket access was denied in this run. Earlier Compose results in the red-team log are historical. [Red-team log](redteam.md) |
| Current frontend checks | **17 passed**. TypeScript check and production build passed. | Run for this report. |
| Git whitespace check | One trailing-space finding in `.github/CODEOWNERS` from `e9d468a`. | Observed with `git diff --check 8d5b16c 3ca344c`. [CODEOWNERS](../.github/CODEOWNERS#L3) |

## Review findings for the demo

1. **Approval-to-outbox is blocked on the traced path.** The API resumes the graph with the reviewer, choice and optional amount. The graph's `act` node then calls `record_decision` using legacy decision fields and supplies no `approval_id`. The current MCP tool accepts `claim_id` and `approval_id`. That mismatch prevents the offline/component results from establishing that an approved browser proposal reaches the transactional outbox. The release evidence needs an authenticated approval through the actual MCP server, with the resulting decision and payout intent checked in PostgreSQL. [Approval resume](../backend/app/routes/triage.py#L592) · [Graph action](../backend/app/agent/graph.py#L404) · [MCP contract](../mcp_server/server.py#L217)
2. **Document and SIU delivery remain disabled.** The application can classify a claim as `NEEDS_INFO` or `REFER_SIU`. The corresponding MCP write tools explicitly return a disabled outcome under TDD-03C. For the demo, distinguish showing a recommendation from sending an operational request or referral. The brief includes both workflows on page 2. [MCP design](capstone/tdd/03c-mcp-delivery.md) · [MCP handlers](../mcp_server/server.py#L235)
3. **The release and evaluation evidence is incomplete.** Brief pages 12–15 call for same-set before/after evaluation, the trainer's unseen seed, cost and latency, a clean-clone Compose run and a tagged candidate. The retrieval benchmark supplies a measured component delta. The current revision still needs the full triage comparison, end-to-end safety and recovery evidence and release verification. No `v1.0` tag was visible locally. [Evaluation report](eval_report.md) · [Operations](ops.md) · [Red-team log](redteam.md)

## Brief and calibration cross-check

The supplied brief confirms **six official build hours** across 21–22 December 2026 and an organizer-stated freeze of **22 December 2026 at 23:59 IST**, subject to a trainer change. This resolves the schedule left open in the approved calibration for the purposes of this report. The brief carries its own 100-point scorecard on pages 12–13. The evidence below maps to those criteria without assigning a score. [Approved calibration](capstone/templates/calibration.md)

| Scorecard area | Evidence at this snapshot |
| --- | --- |
| Framing and architecture · 28 | Original problem and decision split carried forward. Versioned retrieval and durable review/run state are visible extensions. [Framing](framing.md) · [Architecture](architecture.md) |
| MCP integration · 10 | Typed scoped tools, authorization service and transactional outbox components exist. The approval-to-commit path has the integration blocker above. |
| Full-stack delivery · 25 | Browser, API, Compose and CI are present. Frontend checks passed locally. The tagged clean-clone run remains open. |
| Evaluation rigour · 15 | Retrieval shows a measured gain. The full same-case candidate evaluation and trainer-seed run remain open. |
| Guardrails, safety and cost · 15 | Screening, bounded model execution and red-team checks have implementation evidence. Live cost, boundary-wide PII and full approval/outbox verification remain open. |
| Presentation and defence · 7 | The comparison supports the architecture and evaluation segments. Rehearsal, fallback recording and panel readiness were outside this comparison. |

## Reproduce the comparison

```bash
git diff --stat 8d5b16c 3ca344c
git diff --find-renames 8d5b16c 3ca344c
git log --first-parent --oneline 8d5b16c..3ca344c
git diff --check 8d5b16c 3ca344c
uv run --locked pytest tests/test_retrieval_eval.py -q
```

The first-parent history traces the work from workflow and model design through retrieval, persistence, MCP, UI/replay, evaluation, safety and operations, ending with the app-owned authentication merge. [Full Git comparison](https://github.com/incursionarmorjamal-06/claimsense/compare/8d5b16c...3ca344c)
