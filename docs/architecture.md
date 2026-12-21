# ClaimSense architecture

This is the canonical design for ClaimSense. **PostgreSQL is the runtime database. pgvector is the PostgreSQL extension used for policy-clause retrieval.** The [checkout baseline](#checkout-baseline) records the implementation gaps at `8d5b16c`. See the [architecture review](architecture-review.md) for release findings.

## Target architecture

The first increment runs one FastAPI instance and one LangGraph workflow. The frontend's Nginx proxies REST and SSE directly to FastAPI. PostgreSQL is the system of record and commit boundary for run/action state, claim versions, proposal versions, approvals, timelines, audit events, and the transactional outbox. pgvector stores policy-clause embeddings and supports similarity search within the published policy product, version, and effective-date scope; PostgreSQL full-text search may provide lexical ranking, but is not BM25. The initial deployment needs neither a dedicated load balancer nor a shared cache. These are target properties, not claims that the current checkout already implements them.

```mermaid
flowchart LR
    UI["Frontend (frontend/)<br/>React via HTTPS gateway"] -->|"REST + SSE"| API["FastAPI<br/>Handler identity and run API"]
    API <-->|"Runs, timelines and versioned approvals"| DB[("PostgreSQL + pgvector")]
    API -->|"Start or resume one workflow"| Graph["LangGraph<br/>Validate before approval and commit"]
    MCP["Private claims MCP"] -->|"Claim evidence"| PII["PII guard<br/>Minimize and redact evidence"]
    PII -->|"Screened evidence"| Graph
    Graph -->|"Minimized structured assessment"| Model["External model"]
    Graph -->|"Read evidence and persist authorized action intent"| MCP
    Graph -->|"Checkpoints and events"| DB
    Graph -->|"Vector retrieval scoped to product and policy version"| DB
    MCP -->|"Transactional outcome and audit"| DB
    Graph -.->|"Allowlisted run telemetry"| Trace["Langfuse container<br/>Traces and evaluation scores"]
    Graph -.->|"Sampled, PII-screened evaluation records"| Judge["LLM judge<br/>Separate evaluation worker"]
    Judge -.->|"Rubric scores by run ID"| Trace
```

1. **Minimize before state.** Enforce an allowlist at intake/MCP read boundaries so raw PII never enters LangGraph state, checkpoints, prompts, SSE, traces, or evaluation exports. Cover all evidence fields and documents, not only claimant statements. Keep necessary originals in a restricted evidence store and pass only screened, purpose-limited evidence onward. Treat user and document text as untrusted instructions.
2. **Make guard failures terminal.** Separate hard stops from warnings. Invalid/unsafe evidence, schema or citation failures, exhausted input/model budgets, failed output-PII checks, stale claim versions, and missing required override notes must not reach approval or writes. Enforce required notes at the API schema and workflow boundaries. Keep fraud rules and settlement deterministic.
3. **Bind approval to the action.** Authenticate the reviewer and authorize their role, organization, claim access, and approval limits server-side; a request-supplied reviewer name is not identity. Bind approval to `(claim_id, claim_version, proposal_version, action_hash, reviewer_id)` and an expiry. Revalidate at commit. Any edit creates a new proposal version and invalidates prior approval. Default to no automatic approval; enable it only for an explicit, policy-backed action rule. Resolve the approval policy for document requests and SIU referrals before enabling those writes.
4. **Commit intent once; deliver recoverably.** At the PostgreSQL boundary, atomically record the accepted outcome, claim transition, audit event, and outbox intent. A separate dispatcher/adapter delivers external actions using a stable `action_id` and downstream idempotency key where supported. Persist delivery states including `PENDING`, `IN_FLIGHT`, `SUCCEEDED`, `UNKNOWN`, and `FAILED`; reconcile uncertain results before retrying, and expose bounded retries and dead-letter/reconciliation handling. A database uniqueness constraint deduplicates the business action, not merely a workflow run. Never combine a direct external delivery with an independent MCP/JSONL commit path.
5. **Recover safely under concurrency.** Use optimistic `claim.version` checks on every write and fenced leases for workers. Treat LangGraph checkpoints and business-state/outbox transactions as separate commits: recover by replaying durable, idempotent actions, not by assuming they commit atomically. Acknowledge jobs only after recoverable state is durable. Verify duplicate, stale, interrupted, and uncertain operations.
6. **Scope evidence and protect boundaries.** Retrieve only published clauses applicable to the claim's product, policy version, and effective date, including applicable GENERAL clauses. Persist cited clause IDs and content/chunk hashes with each proposal. Authenticate MCP callers with audience-bound, least-privilege credentials that support short lifetimes, rotation, and revocation; each tool also checks caller, claim, and action context. The model cannot authorize or directly perform writes.
7. **Measure and operate.** Propagate actual provider token usage, cost, latency, and guard outcomes through model adapter, API, and SSE; never report fabricated zero usage. Make evaluation side-effect-free. Run the asynchronous judge on screened snapshots with separate concurrency, rate, and cost budgets; never give it MCP write access. Report baseline and candidate results on identical claims and policy versions. Expose separate readiness for PostgreSQL, pgvector, MCP, and model dependencies.
8. **Verify the VM release.** Fix package and CI paths and test a clean checkout. Use tagged images, runtime secrets, persistent data, private networking, migrations, backup/restore, retention/deletion rules, secret rotation, provider-outage behavior, and rollback criteria. Verify approval, rejection, stale work, restart recovery, delivery reconciliation, and restore recovery.

Store stable clause IDs, text, policy versions, and embeddings together so retrieved evidence remains citable. Scope searches to the policy in force for the claim and its applicable GENERAL clauses. Verify retrieval against known citations and verify that a paused thread resumes from its PostgreSQL checkpoint after restart.

[Agent design diagram (Mermaid source)](agent-design.mmd)

### PII and evaluation boundaries

- **PII guard.** Minimize and redact at intake/read boundaries before graph state or checkpoint creation; screen every evidence field, document, model output, SSE payload, trace, and export. Apply a fail-closed export allowlist and suppress records that fail. Store raw evidence only where required, in a separately access-controlled store with defined retention.
- **Prompt-injection boundary.** Treat claimant statements, uploaded documents, retrieved text, and model output as data, never authority. Delimit and screen untrusted content, validate structured outputs and citations deterministically, and keep tool permissions outside model control.
- **LLM judge.** Score sampled recommendations for grounding, citation support, and rationale quality. Run judging asynchronously on redacted snapshots with separate rate and cost budgets, and link rubric scores to Langfuse runs using an opaque run ID. Deterministic validation and authorized approval control live outcomes. The judge has no MCP write access.

### Proposed asynchronous scale-up

Use the single-workflow Compose design for the capstone vertical slice with simulated delivery. Bound asynchronous provider I/O, MCP calls, and each run with deadlines; measure MCP session setup separately from tool time. Add an execution pool when request lifetime or worker isolation is a measured constraint, persisting accepted runs before background execution and serving SSE from persisted events. Add Redis Streams and per-stage worker pools only when a stage needs independent capacity or recovery. Base the decision on measured queue age, provider saturation, database connection-pool wait, throughput, and recovery time, and capacity-test sustained arrivals, bursts, and dependency outages. Bound queue length, worker concurrency, database pools, and model requests. Enable HTTP load balancing at the existing ingress when deploying multiple FastAPI replicas. The same ingress must support long-lived SSE connections with proxy buffering disabled.

[System design diagram (Mermaid source)](system-design.mmd)

| Boundary | Proposed behavior |
| --- | --- |
| Dispatch and recovery | Commit each business transition and outbox intent in one PostgreSQL transaction; do not imply that Redis publication or a LangGraph checkpoint is in that transaction. The relay republishes unfinished jobs. Workers pull jobs from their stage's [Redis Streams consumer group](https://redis.io/docs/latest/commands/xreadgroup/). Reclaim abandoned jobs only with lease fencing, stable job IDs, bounded retries, and idempotent handlers. Record delivery receipts, `UNKNOWN` results, and dead-letter/reconciliation states before acknowledging completion. |
| Concurrency and capacity | Require an expected claim version on every write. Use bounded worker concurrency, queue admission/limits, and PostgreSQL connection pools; measure queue age, database pool wait, provider throttling, and backlog recovery. Scale API replicas behind ingress only when needed; scale worker stages independently only when measurements justify it. |
| Caching | Start with direct PostgreSQL and pgvector reads. If profiling shows repeated policy-clause reads are a bottleneck, add a bounded, in-process cache for published clause text and metadata, keyed by access scope, product, policy version, effective date, and corpus revision. Cache misses read PostgreSQL. Keep claim-derived rankings, checkpoints, approvals, and private evidence outside this cache. Redis Streams remains the job queue. |
| Approval and delivery | Save the exact screened proposal and release the worker slot during review. Bind approval to reviewer, claim version, proposal version, and action hash; recheck authority and versions at commit. Persist outcome, audit, and delivery intent atomically, then deliver through an adapter with a stable action ID and downstream idempotency key. Reconcile uncertain results before retrying. |
| Browser reconnect | Authorize each SSE connection and replay cursor against the caller and claim. Assign per-claim event sequence numbers transactionally so committed events cannot be skipped by out-of-order global IDs. Replay from `Last-Event-ID` across API replicas; if the cursor is expired or invalid, return the authorized current claim snapshot, not historical events. |
| Cost and latency | Pre/post-processing use zero model calls; normal assessment uses zero or one bounded call and sends minimized evidence. Reuse the saved proposal on approval resume. Count retries against the run budget and track judge usage separately. Propagate actual usage and cost from the model adapter to API/SSE. Compare rules-only and selective-model runs on identical claims and policy versions; report quality, citation support, calls, tokens, cost, and p50/p95 time to recommendation. Measure queue, reviewer, and delivery wait separately. |
| Money and settlement | Store money as integer minor units or an exact decimal type with documented rounding. Define jurisdiction, currency, payout caps, taxes/fees, and duplicate/modified-claim behavior before production payouts. Verify settlement invariants and maximum authorization limits at the commit boundary. |
| Operations and migration | Version database migrations; define backup/restore, disaster recovery, data retention/deletion, secret rotation, provider outage, rollback, and post-restore outbox reconciliation. Test PostgreSQL checkpoint/run migration from the existing SQLite checkpoint and JSONL outcome stores before enabling production recovery claims. |

Define the minimum audit record before release: authenticated user/service identity, claim and proposal versions, action hash, approval and expiry, policy/corpus version, decision/rationale, before/after state, request/run/action IDs, timestamp, and MCP/delivery result. Add source IP and device/session identifiers only under an approved privacy and retention policy.

Release acceptance must demonstrate: raw PII is absent from graph state, checkpoints, prompts, SSE, traces, and judge exports; unsafe evidence, invalid output, exhausted budgets, missing required notes, and stale approvals stop with zero writes; rejection and unauthorized/wrong-claim approvals produce zero writes; concurrent retries create one business outcome; interrupted and uncertain deliveries reconcile without duplicate external actions; policy retrieval returns only applicable published clauses with reproducible citations; authorized SSE replay and expired-cursor snapshot fallback work across replicas; real token/cost values reach API/SSE; and migration, backup restore, and post-restore dispatch recovery preserve outcomes.

[Release findings and verification gaps](architecture-review.md) · [Evaluation report](eval_report.md) · [Red-team notes](redteam.md)

## Checkout baseline

A claims handler opens the queue, selects a claim, starts triage, and reviews the streamed evidence and recommendation. The React client uses Nginx to reach FastAPI. The checkout runs one LangGraph workflow in the API process and still uses its legacy SQLite checkpointer and local BM25 retrieval. The database and retrieval migration is pending. The following table describes observed checkout behavior, including known gaps; it is not the target contract above.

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

**Release blockers from the baseline:** raw claim state can exist before screening; budget/validation findings do not guarantee terminal routing; reviewer identity is request-supplied; document-request and SIU writes bypass coverage approval; decision and payout are separate writes; JSONL deduplication/concurrent recovery are unverified; SSE replay and stale-claim protection are absent. Do not treat those behaviors as acceptable target behavior.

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
