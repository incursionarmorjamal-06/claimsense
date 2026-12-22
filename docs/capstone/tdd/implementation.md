# ClaimSense implementation

The current change hardens the existing single-instance runtime. It uses PostgreSQL for workflow checkpoints, the event journal, outcomes and payout intents. Policy retrieval uses BM25 pending the pgvector work. The six proposed seats can work in parallel with synthetic fixtures while their shared contracts are agreed. [TDD ownership and open decisions](README.md) · [Design and Atlas coverage review](review.md) · [Contract examples](examples.json)

## Runtime fixes and remaining work

| Review finding | Change in this increment | Remaining target work |
| --- | --- | --- |
| MCP read credentials had write access and settlement used two calls | Removed write scopes from read credentials. Disabled direct payout and gated document and SIU writes. One PostgreSQL transaction records the outcome and any payout intent. Duplicate commands return the existing action and concurrent runs cannot record a second outcome for the same claim version. | Approval ledger and audit transaction, delivery worker, receipts and reconciliation, and approved legacy cutover. Payout intents remain pending. |
| Evaluation could write business outcomes | The assessment route uses a graph with read tools, no checkpoint and no write credential. | A separately configured evaluation deployment and independent database grants remain part of the target. |
| Review could apply to a changed proposal | The API checks the simulated reviewer, claim revision, proposal checkpoint version and review expiry. An edited payout requires another review. The MCP tool rechecks the current claim revision before committing. | A durable reviewer registry with role, organization and action limits, plus an action-bound approval ledger. |
| Policy wording lacked a revision | Generated policies now bind to the product and GENERAL wording digest. Retrieval checks the digest and stamps citations. Older fixtures resolve to the available wording. | A historical publication catalog and scoped pgvector index. |
| Scoring inflated primary citations and fraud recall | Primary scoring checks the primary field. Referral precision and recall use all cases. Indicator overlap has its own fractional metric. | Run paired baseline and candidate reports over identical cases plus the unseen seed. |
| Retrying SSE could create another run | Start uses a client-generated idempotency key. The API owns execution separately from the subscription. PostgreSQL journals frames and the browser reconnects with Last-Event-ID. | Authorized snapshot fallback and recovery of work interrupted mid-execution. A persisted paused review can still be resumed from its checkpoint. |
| Usage always showed zero | The API and SSE carry provider counts and estimated cost, with explicit offline and unknown states. | Measured cost budgets and live provider verification. |

## Parallel workstreams

| Seat | Design | Start with | Integration handoff |
| --- | --- | --- | --- |
| A | [Workflow](01-workflow.md) | Run rule and graph cases with fake tools. | Give C and E the screened proposal and review transition. |
| B | [Retrieval](02-retrieval.md), [model](01b-model.md) | Test wording revisions, effective dates and provider usage with fixtures. | Give A retrieval and usage interfaces. Send schema needs to C. |
| C | [Storage](03-persistence-mcp.md), [approval](03b-approval.md) | Build schema and transaction tests with a simulated reviewer registry. | Give A, D and E version, approval, commit and replay interfaces. |
| D | [MCP and delivery](03c-mcp-delivery.md), [operations](07-operations.md) | Test write refusal and simulated receipts using fake commit and delivery services. | Package the API, MCP and dispatcher. Bring up the clean-clone stack with C's migrations and B's import. |
| E | [HTTP and SSE](04-handler-experience.md), [browser](04b-browser.md) | Use fixed SSE frames and a fake versioned approval service. | Provide browser replay and assessment JSON for F. Own shared Pydantic transport edits. |
| F | [Evaluation](05-evaluation.md), [safety](06-safety.md) | Run scoring counterexamples and screen evidence fixtures. | Provide guard fixtures, privacy checks and reproducible reports. |

C owns shared schema edits. D owns shared dependencies and packaging. E owns shared API contracts. Each writer uses the file boundaries in the [TDD index](README.md). Named assignments and approval of the shared contract remain pending.

## Integration and acceptance

1. Agree producer and consumer examples for policy binding, assessment usage, approvals, commit and replay. Record the contract revision and named owners.
2. Merge schema and transport contracts before replacing doubles. Import a fresh seed and prove one screened read-only assessment across the real dependencies.
3. Exercise one approval, one edit with stale replay, one rejection and one duplicate retry. Check outcome and intent counts. Restart with a paused claim and verify replay. Test uncertain delivery after the dispatcher lands.
4. Run the golden set on identical baseline and candidate inputs, then run an unseen seed. Record citation validity, referral precision and recall, payout accuracy, p50 and p95 latency, and usage availability.
5. Run the Python suite, frontend build and clean-clone Compose demo. Capture the revision and results at the [design checkpoint](../templates/checkpoint.md).

The calibrated release covers restart on one instance, a clean Compose run and
privacy-minimized Langfuse traces with deterministic evaluation scores. The
async LLM judge, multi-replica replay, Redis Streams and a full VM recovery
drill remain stretch scope. The reviewer limits, document requests and SIU
policy, and historical data import still require decisions recorded in the
[TDD index](README.md).
