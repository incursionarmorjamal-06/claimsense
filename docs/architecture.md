# ClaimSense architecture

This is the canonical design for ClaimSense. **PostgreSQL is the runtime database. pgvector is the PostgreSQL extension used for policy-clause retrieval.** The [checkout baseline](#checkout-baseline) records the implementation gaps at `8d5b16c`. See the [architecture review](architecture-review.md) for release findings.

## Target architecture

The first increment runs one FastAPI instance and one LangGraph workflow. The frontend's Nginx proxies REST and SSE directly to FastAPI. PostgreSQL stores workflow checkpoints, run state, claim timelines, versioned approvals, outcomes, and the transactional outbox. pgvector stores policy-clause embeddings and supports similarity search within the relevant policy product and version. The initial deployment needs neither a dedicated load balancer nor a shared cache.

```mermaid
flowchart LR
    UI["Frontend (frontend/)<br/>React via HTTPS gateway"] -->|"REST + SSE"| API["FastAPI<br/>Handler identity and run API"]
    API <-->|"Runs, timelines and versioned approvals"| DB[("PostgreSQL + pgvector")]
    API -->|"Start or resume one workflow"| Graph["LangGraph<br/>Validate before approval and commit"]
    MCP["Private claims MCP"] -->|"Claim evidence"| PII["PII guard<br/>Minimize and redact evidence"]
    PII -->|"Screened evidence"| Graph
    Graph -->|"Minimized structured assessment"| Model["External model"]
    Graph -->|"Read evidence and commit approved actions"| MCP
    Graph -->|"Checkpoints and events"| DB
    Graph -->|"Vector retrieval scoped to product and policy version"| DB
    MCP -->|"Transactional outcome and audit"| DB
    Graph -.->|"Allowlisted run telemetry"| Trace["Langfuse container<br/>Traces and evaluation scores"]
    Graph -.->|"Sampled, PII-screened evaluation records"| Judge["LLM judge<br/>Separate evaluation worker"]
    Judge -.->|"Rubric scores by run ID"| Trace
```

1. **Validate before approval or writes.** Minimize evidence before checkpointing or model calls. Keep fraud rules and settlement deterministic. Revalidate edits against a new proposal version. Stop on invalid evidence, an unsafe result, or exhausted budgets.
2. **Bind approval and persist outcomes.** Store the handler identity, claim, proposal version, and exact approved action. A proposed MCP commit tool verifies the approval and atomically records outcome, claim status, audit, and any simulated payout intent. A repeated commit returns the persisted outcome. Coverage decisions and payouts require approval. Confirm the treatment of document requests and SIU referrals against the organizer's detailed contract before changing their routes.
3. **Measure and verify.** Run Langfuse as a dedicated container in the target deployment. Send allowlisted run metadata such as duration, token counts, cost, and guard outcomes. Make evaluation side-effect-free and report baseline and candidate results on the same cases.
4. **Verify the VM release.** Fix package and CI paths and test a clean checkout. Use tagged images, runtime secrets and persistent data, and keep MCP and the database on the private network. Verify readiness, approval and rejection, restart recovery, and rollback.

Store stable clause IDs, text, policy versions, and embeddings together so retrieved evidence remains citable. Scope searches to the policy in force for the claim and its applicable GENERAL clauses. Verify retrieval against known citations and verify that a paused thread resumes from its PostgreSQL checkpoint after restart.

[Agent design diagram (Mermaid source)](agent-design.mmd)

### PII and evaluation boundaries

- **PII guard.** Minimize and redact claim evidence before model calls or workflow checkpoints. Screen model output before it reaches the reviewer. Export allowlisted telemetry fields and send the judge only screened evidence and output. Suppress records that fail the export check.
- **LLM judge.** Score sampled recommendations for grounding, citation support, and rationale quality. Run judging asynchronously with a separate budget, and link rubric scores to Langfuse runs using an opaque run ID. Deterministic validation and human approval control the live outcome. The judge has no MCP write access.

### Proposed asynchronous scale-up

Use the single-workflow Compose design for the capstone vertical slice with simulated delivery. Add independently scalable worker pools when queueing, recovery, or measured load calls for them. Enable HTTP load balancing at the existing ingress when deploying multiple FastAPI replicas. The same ingress must support long-lived SSE connections with proxy buffering disabled.

[System design diagram (Mermaid source)](system-design.mmd)

| Boundary | Proposed behavior |
| --- | --- |
| Dispatch and recovery | Commit the claim update, timeline event, job completion, and any next job intent in one PostgreSQL transaction. The relay republishes unfinished dispatches. Workers pull jobs from their stage's [Redis Streams consumer group](https://redis.io/docs/latest/commands/xreadgroup/). Add consumers to scale a stage without a worker load balancer. Consumer groups support reclaiming abandoned jobs. Stable job IDs deduplicate deliveries, and claim versions and fenced leases prevent stale workers from committing. |
| Caching | Start with direct PostgreSQL and pgvector reads. If profiling shows repeated policy-clause reads are a bottleneck, add a bounded, in-process cache at the retrieval layer for published clause text and metadata. Key it by access scope, product, policy version, and corpus revision. Cache misses read PostgreSQL. Keep retrieval rankings derived from claim text, claim records, checkpoints, and approvals outside this cache. Redis Streams remains the job queue. |
| Approval and delivery | Save the exact proposal and release the worker slot during review. Resume from the shared checkpoint. Post-processing rechecks reviewer authority and the approved proposal and uses a stable action ID through delivery. Persist the outcome or reconcile uncertain delivery before retrying. |
| Browser reconnect | Authorize replay from the last event ID across API replicas. Reload the claim snapshot when the replay cursor has expired. |
| Cost and latency | Pre- and post-processing use zero model calls. Normal assessment uses zero or one model call and sends minimized evidence. Reuse the saved proposal on approval resume. Count retries against the assessment budget and track LLM judge usage separately. Compare rules-only and selective-model runs on the same claims, including quality, citations, calls, tokens, cost, and p50/p95 time to recommendation. Measure queue wait, reviewer wait, and delivery separately. |

[Release findings and verification gaps](architecture-review.md) · [Evaluation report](eval_report.md) · [Red-team notes](redteam.md)

## Checkout baseline

A claims handler opens the queue, selects a claim, starts triage, and reviews the streamed evidence and recommendation. The React client uses Nginx to reach FastAPI. The checkout runs one LangGraph workflow in the API process and still uses its legacy SQLite checkpointer and local BM25 retrieval. The database and retrieval migration is pending.

```mermaid
flowchart LR
    Handler["Claims handler"] --> UI["React + TypeScript<br/>Nginx frontend gateway"]
    UI -->|"Queue, detail, triage and approval"| API["FastAPI<br/>REST + SSE"]
    API -->|"Progress, evidence and results"| UI
    API -->|"Queue and detail reads"| MCP["FastMCP<br/>Scoped bearer tokens"]
    API --> Graph["In-process LangGraph<br/>One triage workflow"]
    Graph -->|"Load claim, policy and history<br/>Write outcome through act"| MCP
    Graph -->|"BM25 + product and GENERAL clauses"| Clauses[("Local policy wordings")]
    Graph -->|"Live assessment only"| Model["External model<br/>Structured response"]
    MCP -->|"Read"| Fixtures[("Claims, policies and history")]
    MCP -->|"Append outcome records"| Outbox[("JSONL outbox")]
```

| Boundary | Current behavior |
| --- | --- |
| Browser and API | `GET /claims` and `GET /claims/{id}` load the queue and detail. `POST /claims/{id}/triage` streams node status, clause evidence, guard events, and the result. `POST /approvals/{thread_id}` resumes a paused graph and streams the outcome. The API also exposes a non-streaming triage route. Browser streams have no event replay. |
| Model and data | The assessment uses the claim with its claimant statement replaced by redacted text, selected policy fields, derived facts, and clause evidence. The original claim still enters graph state before screening. With no API key, the assessment uses deterministic offline code. Runtime MCP tools do not read `customers.json` or evaluation labels. |
| Runtime and storage | Compose defines frontend, API, and MCP services. Its data mount holds fixture records, policy wordings, and outbox files. The queue reads fixture statuses. Cold startup through Compose remains unverified. |
| Caching | The legacy retrieval module caches BM25 index objects in process. Compose has no shared cache service. |
| Observability | SSE exposes progress and guard events to the handler. The API exposes `/health` and a basic Prometheus-text `/metrics` endpoint. The graph tracks model usage, but API responses currently return zero tokens and cost. JSONL records capture outcome actions. A trace exporter and a cost and latency dashboard are pending. |

[API routes](../api/app/routes/triage.py) · [Graph and model evidence](../api/app/agent/graph.py) · [Metrics](../api/app/main.py) · [Compose](../docker-compose.yml)

## Current workflow and MCP permissions

```mermaid
flowchart TD
    Start(["Start triage"]) --> Load["Load claim, policy and history<br/>Check input budget"]
    Load --> Screen["Redact claimant statement<br/>Flag instruction-like content"]
    Screen --> Fraud{"Two or more fraud indicators?"}
    Fraud -->|"Yes"| Refer["act: refer to SIU"]
    Fraud -->|"No"| Retrieve["Retrieve and rank policy clauses"]
    Retrieve --> Assess["Assess once with structured output<br/>or use deterministic offline assessment"]
    Assess --> Rules["Reconcile policy facts<br/>Calculate payout in code"]
    Rules --> Validate["Check citations, rationale and amount<br/>Record validation findings"]
    Validate --> Outcome{"Route by decision"}
    Outcome -->|"REFER_SIU"| Refer
    Outcome -->|"NEEDS_INFO"| Docs["act: request documents"]
    Outcome -->|"COVERED or NOT_COVERED"| Approve["Pause with LangGraph interrupt"]
    Outcome -->|"Other"| Halt["Halt"]
    Approve -->|"Reject"| Halt
    Approve -->|"Approve or edit with a note"| Commit["act: record decision<br/>Issue payout for positive covered amount"]
```

BM25 ranks clause evidence. The full product and GENERAL clause set remains available to assessment and citation checks. Deterministic code reconciles policy facts and calculates settlement, including depreciation, caps, sub-limits, and deductibles. Budget failures set a stop reason and output validation records findings, while the existing edges can still continue. An override without a note stops before the writes. The resume route checks for pending graph steps and accepts the reviewer name from the request.

| MCP credential | Scopes | Tools |
| --- | --- | --- |
| Read token | `claims:read`, `policies:read` | `list_open_claims`, `get_claim`, `get_policy`, `get_claim_history` |
| Read token | `claims:write` | `request_documents`, `refer_to_siu`. These routes run without the coverage approval interrupt. |
| Decide token | `claims:decide`, `payments:write` | `record_decision`, `issue_payout`. The graph uses this credential in `act` after coverage approval. |

FastMCP serves streamable HTTP at `/mcp` and checks scopes for each tool. Outcome writes use per-thread action keys and scan the target JSONL file before appending. Decision and payout use separate calls. Concurrent deduplication and recovery after a partial write remain unverified.

[Workflow and approval branches](../api/app/agent/graph.py) · [MCP tools and outbox](../mcp_server/server.py) · [Decision records](decisions.md)

## Repository map

| Path | Role |
| --- | --- |
| [`frontend/src/`](../frontend/src/) | Claims queue, detail, stream parser, recommendation, and approval UI |
| [`api/app/`](../api/app/) | FastAPI routes and contracts, LangGraph, retrieval, model adapter, and guards |
| [`mcp_server/`](../mcp_server/) | Claims tools, bearer scopes, and outcome storage |
| [`data/`](../data/) | Synthetic fixtures, policy wordings, and evaluation labels. Runtime writes go to the outbox. |
| [`eval/`](../eval/) and [`tests/`](../tests/) | Golden dataset, scoring harness, and unit tests |
| [`scripts/`](../scripts/) and [`docker-compose.yml`](../docker-compose.yml) | Fixture generation and local service configuration |
