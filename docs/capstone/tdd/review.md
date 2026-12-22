# Design review against the BRD and Atlas Day 19

**Changes requested before integration.** Review of the initial seven drafts against [BRD](../templates/brief.md), [calibration](../templates/calibration.md), [architecture](../../architecture.md), checkout 633618f and the supplied Atlas Copilot buzzwords.md. The [revised split](README.md) supports six simultaneous starts with doubles. Actual integration needs the agreed API, schema and policy. The checks below remain pending in code.

## Findings by impact

| Priority and evidence | Failure | Design correction and verification |
| --- | --- | --- |
| Critical · BRD 3/6, [MCP scopes](../../../mcp_server/server.py#L28), [graph actions](../../../backend/app/agent/graph.py#L330) | Read credentials can write. Separate decision and payout calls permit partial success. | 03B/03C use a single approved commit and dispatcher. Deny every read-token write and kill dispatch after acceptance. |
| Critical · BRD 5/7, [triage/run](../../../backend/app/routes/triage.py#L135), [harness](../../../eval/harness.py#L69) | The harness calls the interactive graph. Running an evaluation can trigger side effects. | 01/04/05 isolate assessment with no durable writer. Verify every decision branch and unchanged stores. |
| High · BRD 3, [ApprovalIn](../../../backend/app/contracts.py#L37) | A thread plus reviewer string cannot establish which version was reviewed. Old requests can approve edited work. | 03B/04 require versions and server validation. Replay an old approval after edit and restart. Expect conflict and no outcome. |
| High · BRD 4, [generated policy fields](../../../scripts/generate_claims_data.py#L470) | Policy wording version is absent. Incident-date filtering can hide the clause needed for an out-of-period denial. | 02/03 bind a manifest at import. Test expired policy with GEN-1.1 and conflicting publications. |
| High · BRD 7, [scorer](../../../eval/harness.py#L20) | A secondary citation can mask a wrong primary. Partial fraud recall counts as success. Distractor accuracy can hide false referrals. | 05 adds negative controls and rescores both runs. Confirm exact organizer definitions before claiming rubric scores. |
| High · BRD journey, [stream](../../../backend/app/routes/triage.py#L146) | Retrying the stream POST risks a second run. A disconnect can interrupt execution. | 03/04/04B separate start and replay. Drop the connection before the first event and reuse the command key. Assert one run. |
| Medium · BRD 7, [result assembly](../../../backend/app/routes/triage.py#L78) | Zero usage can hide provider costs. | 01B/04 distinguish offline and unknown usage. Compare provider fixture, JSON, SSE and report. |

### Reproduced scoring failure

At 633618f, calling score_case with expected REFER_SIU, primary GEN-3.1 and indicators a/b, then returning COVERED, primary TRAVEL-2.2, secondary GEN-3.1 and indicator a produced primary_clause_correct = true and case recall = 0.5. Calling aggregate on that single result reported fraud_recall = 1.0. The corrected scorer should report wrong primary, zero referral recall and 0.5 indicator recall for that case.

## Atlas topic coverage

Each row maps a section of the supplied reference to ClaimSense design evidence. Coverage denotes a design commitment. Implementation and test evidence have separate checkpoints.

| Atlas section | ClaimSense design and proof | Scope boundary |
| --- | --- | --- |
| Product and workflows | 01/04B · cited triage, read-only assessment, editable review, recovery demo | Ticket chat and CRM excluded |
| Python, APIs and data | 03/04 · typed Pydantic, FastAPI, OpenAPI, async I/O, validated seed import and duplicate tests | JSON fixtures replace Atlas ticket ETL |
| React and streaming | 04/04B · TypeScript, Vite, SSE parsing, Last-Event-ID, heartbeat, AbortController and keyboard test | No WebSocket or token stream dependency |
| LLMs and prompting | 01B/06 · structured output, versioned prompts, offline replay, injection and timeout tests | Additional providers optional |
| RAG | 02 · chunking, pgvector cosine ranking, scoped citations, BM25 comparison, recall and refusal | Hybrid fusion, HNSW and reranking require measured need |
| Agents and orchestration | 01/03C · typed LangGraph, conditional edges, MCP allowlist and handoff tests | Single workflow, no supervisor fleet |
| Human approval and recovery | 03/03B · interrupt, resume, PostgreSQL checkpoints, version checks and duplicate tests | Simulated ID, production authentication deferred |
| Queues and scale | 03C/07 · durable outbox, leases, simulator reconciliation and crash test | Redis Streams and multi-replica replay stretch |
| Cost and reliability | 01B/04 · bounded calls, usage settlement, deadlines, cancellation and cost per run | No shared cache required |
| Evaluation and critic | 05/06 · frozen cases, unseen seed, prompt replay, parity, adverse cases, p50/p95 | Async judge stretch. Atlas dataset sizes and 30% target excluded |
| Observability, security and quality | 04/06/07/08 · Prometheus metrics, privacy canaries, least privilege, pytest and UI checks | Langfuse traces/scores committed; async judge stretch |
| Deployment and delivery | 07/04B · Compose, Nginx, migrations, probes, rollback and clean clone | Full VM drill stretch |
| Documentation and demo | 01/07 · diagrams, trade-offs, timed approval, failure and restart walkthrough | ClaimSense uses a 20-minute presentation |

## Scorecard handoff

| BRD points | Evidence owner and proof |
| --- | --- |
| 28 framing | A documents a design alternative and measured trade-off with B's retrieval results. |
| 10 MCP | D demonstrates forbidden writes and C supplies atomicity evidence. |
| 25 full stack | E demonstrates review and replay. D supplies CI and clean-clone output. |
| 15 evaluation | F supplies same-set results and unseen-seed report. |
| 15 safety and cost | F supplies red-team evidence, B supplies usage and C verifies outbox approvals. |
| 7 presentation | D coordinates the six speakers and recorded fallback. |

Pending decisions and their effect on integration are recorded in the [handoff](README.md#design-decisions-for-jamal).
