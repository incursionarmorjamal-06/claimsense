# ClaimSense

**AI-Assisted Insurance Claims Triage and Human-Controlled Decision Support**

> Submission repository: https://github.com/incursionarmorjamal-06/claimsense

---

## 1. Executive Summary

ClaimSense is a full-stack insurance claims triage application developed for
Aster General Insurance. It helps claims handlers move from an open claim to a
reviewable, cited recommendation while keeping consequential decisions under
human control.

The application combines deterministic insurance rules, policy-clause
retrieval, structured AI assessment, live workflow events, scoped MCP tools,
durable persistence and role-controlled approvals. The system supports a
complete demonstration journey:

**Select a claim → run triage → inspect the live workflow → review evidence →
approve, edit or reject → record the outcome with an audit trail.**

ClaimSense is designed to be understandable and explainable. Insurance facts,
settlement calculations and final validation remain deterministic. The optional
AI component produces structured assessment data; it does not perform direct
database writes or bypass human approval.

---

## 2. Problem Statement

Claims handlers must review claimant statements, verify policy periods and
required documents, find relevant policy language, identify fraud indicators,
calculate payouts and document decisions. This work is repetitive, time-sensitive
and consequential.

ClaimSense reduces that operational burden by presenting handlers with:

- a consistent recommendation;
- supporting policy clauses;
- a deterministic payout breakdown;
- missing-document findings;
- fraud indicators and rationale;
- guard and validation results;
- explicit approval, edit and rejection controls.

The goal is not to replace the claims handler. The goal is to improve the
quality and consistency of triage while keeping the licensed human accountable
for the final decision.

---

## 3. Users and Primary Journey

### Target users

- **Claims handlers:** review claims and recommendations.
- **Team leaders:** coordinate triage and review decisions.
- **Administrators:** manage accounts, claim scopes and action permissions.

### User journey

1. Sign in to the application.
2. Open the claims queue.
3. Select a claim.
4. Start triage.
5. Follow live status, evidence, guard and decision events.
6. Review the proposed decision, citations, payout and rationale.
7. Approve, edit with a required note, or reject the proposal.
8. Inspect the recorded outcome and delivery state.

The primary demo journey demonstrates an approved decision and one controlled
failure or rejection.

---

## 4. Key Features

### Intelligent triage

- Deterministic MOTOR, HOME and TRAVEL settlement calculations.
- Fraud indicator detection and SIU referral routing.
- Missing-document detection.
- Policy-period and exclusion checks.
- Structured optional AI assessment.
- Deterministic reconciliation of model output with insurance rules.

### Explainable policy evidence

- BM25 retrieval across applicable policy clauses.
- Product and GENERAL clause coverage.
- Expandable policy-clause presentation.
- Citation validation and policy-revision checks.
- Clear separation of primary clauses from supporting evidence.

### Human-in-the-loop approval

- Approval required before consequential coverage decisions are recorded.
- Approve, edit with note and reject options.
- Claim, proposal and action version binding.
- Required override notes.
- Stale or unauthorized approval rejection.
- Server-side revalidation before commit.

### Secure authentication and authorization

- App-owned reviewer authentication.
- Reviewer, leader, developer and administrator roles.
- Claim-level and action-level scopes.
- Payout-limit controls.
- Separate bearer credentials for read, decide, document, SIU and payout tools.
- Public sign-up disabled.

### Live workflow experience

- Server-sent events for live triage progress.
- Replay support using `Last-Event-ID`.
- Snapshot fallback after API restart or cursor expiry.
- Loading, guard, stop, retry and approval states.
- Result, rationale and payout presentation.

### Durable and recoverable processing

- PostgreSQL is the system of record.
- Versioned claim and proposal state.
- Transactional outcome, audit and outbox persistence.
- Idempotent action keys.
- Separate payout dispatcher and reconciliation state.
- SSE replay and snapshot fallback.

### Observability and evaluation

- Self-hosted Langfuse observability profile.
- Allowlisted trace metadata.
- Deterministic evaluation scores.
- Explicit privacy boundaries.
- Separate baseline and unseen-seed evaluation support.
- P50/P95 latency and cost reporting in the evaluation protocol.

---

## 5. System Architecture

```mermaid
flowchart LR
    UI["React frontend"] -->|"REST and SSE"| API["FastAPI"]
    API -->|"Workflow state and events"| DB[("PostgreSQL")]
    API -->|"Start or resume workflow"| Graph["LangGraph workflow"]
    Graph -->|"Minimized evidence"| Guards["PII and prompt guardrails"]
    Guards -->|"Structured assessment request"| Model["Optional OpenAI-compatible model"]
    Graph -->|"Read claim and policy information"| MCP["FastMCP claims tools"]
    MCP -->|"Authorized writes and receipts"| DB
    Graph -->|"Policy scope and retrieval"| Retrieval["BM25 policy retrieval"]
    Graph -.->|"Allowlisted metadata"| Trace["Langfuse"]
```

### Request flow

1. The frontend requests triage from the FastAPI API.
2. The API loads the claim and starts or resumes the LangGraph workflow.
3. Claim evidence is screened and minimized before model or trace boundaries.
4. Deterministic rules and policy retrieval determine the available evidence.
5. An optional structured model call provides bounded assessment.
6. Business rules reconcile the assessment, payout and routing.
7. The workflow pauses before consequential actions.
8. A reviewer approves, edits or rejects the proposal.
9. The MCP service validates the action and records the authorized outcome.

### Core source areas

| Area | Responsibility |
| --- | --- |
| [`frontend/src/`](../../frontend/src/) | Claims queue, live triage stream, result view and approval UI |
| [`backend/app/`](../../backend/app/) | API routes, contracts, workflow, guards, model adapter and retrieval |
| [`mcp_server/`](../../mcp_server/) | FastMCP tools, authorization scopes and durable action recording |
| [`db/`](../../db/) | Versioned PostgreSQL migrations |
| [`data/`](../../data/) | Synthetic fixtures and policy wordings |
| [`eval/`](../../eval/) | Golden-set builder and HTTP evaluation harness |
| [`tests/`](../../tests/) | Backend, MCP, safety, persistence and operations tests |
| [`docs/`](../../) | Architecture, setup, evaluation, safety and operations evidence |

The complete architecture is documented in
[docs/architecture.md](../architecture.md).

---

## 6. Deterministic Business Rules

ClaimSense applies the rule priority order before presenting a recommendation:

1. Refer to SIU when at least two fraud indicators are present.
2. Return `NOT_COVERED` when the incident is outside the policy period.
3. Return `NOT_COVERED` for a qualifying exclusion or failed cover condition.
4. Return `NEEDS_INFO` when required documents are missing.
5. Otherwise return `COVERED` and calculate the payout.

Fraud indicators include:

- incident within 15 days of policy inception;
- at least three prior claims within 12 months;
- reporting more than 30 days after the incident.

Settlement rules are implemented in code and include coverage caps,
deductibles, depreciation, jewellery sub-limits and baggage-delay compensation.
The model does not replace the settlement or rule engine.

---

## 7. Safety and Governance

ClaimSense uses several independent safeguards:

### Input minimization

- Claimant text is screened for PII and instruction-like content.
- Synthetic evidence is minimized before entering workflow state.
- Raw customer fixtures are not exposed to the model or MCP tools.

### Prompt-injection protection

- Claimant statements and policy text are treated as untrusted data.
- Instruction-like content is flagged.
- Fraud rules and settlement logic do not follow model instructions.
- The model receives no direct write authority.

### Structured output validation

- Model assessment uses typed contracts.
- Invalid structure or values fail safely.
- Citation IDs, policy revisions and content hashes are validated.
- Required business fields are checked outside the model.

### Approval controls

- No direct write occurs simply because the model recommends an action.
- Coverage decisions remain paused for human approval.
- Approval is bound to the claim, proposal, action and authenticated reviewer.
- Edit operations create a new proposal version.
- Rejection and stale or unauthorized approvals produce no write.

### Explainable outcomes

- Decisions include a rationale and cited clauses.
- Guard findings and missing evidence are exposed to the handler.
- Audit and out-of-band delivery records preserve traceability.

Known residual risks and open verification items are recorded in
[docs/redteam.md](../redteam.md).

---

## 8. Evaluation Approach

The project includes a reproducible golden-set builder and HTTP harness.

The evaluation protocol measures:

- decision accuracy;
- exact payout accuracy;
- payout within a one-rupiah tolerance;
- primary-clause accuracy;
- missing-document matching;
- claim-level fraud recall and precision;
- single-indicator false referral rate;
- citation validity;
- latency at P50 and P95;
- model usage and cost where applicable.

Citation validity is evaluated separately from primary-clause equality.
Undefined rates are reported as `null`, while timeouts and invalid responses
remain failed cases.

The evaluation design separates baseline and candidate results by claim set,
seed and policy revision. Unseen-seed checks use regenerated fixtures rather
than claims that appear in the local golden set.

Baseline-versus-candidate results, including an unseen-seed-7 run, are
documented in [docs/eval_report.md](../eval_report.md); the latest offline
baseline results are in
[eval/reports/baseline_offline.json](../../eval/reports/baseline_offline.json)
(22 cases; decision, payout, clause, missing-document and fraud metrics at
1.0; p50 ≈ 99 ms, p95 ≈ 172 ms). An unseen-seed run on regenerated seed-7
fixtures (21 cases) is in
[eval/reports/unseen_seed7_offline.json](../../eval/reports/unseen_seed7_offline.json)
(all metrics at 1.0; p50 ≈ 124 ms, p95 ≈ 411 ms), and a full live-model run
on gpt-4o-mini over the same 21 unseen-seed cases is in
[eval/reports/unseen_seed7_live21.json](../../eval/reports/unseen_seed7_live21.json)
(decision accuracy 95.2%, payout exact accuracy 85.7%, citation validity and
fraud recall/precision at 1.0; 13 live calls measured at ≈ $0.013 total,
8 guard-path cases bypassed the model by design; p50 ≈ 2.8 s, p95 ≈ 4.1 s).
Because the golden set's expected values are produced by the same
deterministic fixture pipeline as the claims, perfect offline scores
demonstrate consistency with the rule engine rather than independent
correctness — the live run above is the more meaningful correctness signal.

---

## 9. Technology Stack

| Layer | Technology |
| --- | --- |
| Frontend | React 19, TypeScript, Vite |
| API | Python, FastAPI |
| Workflow | LangGraph |
| Agent tools | FastMCP |
| Database | PostgreSQL |
| Target vector retrieval | pgvector |
| Current retrieval | BM25 with policy and GENERAL clause scope |
| Observability | Self-hosted Langfuse |
| Containers | Docker and Docker Compose |
| Backend tooling | uv, Ruff, mypy, pytest |
| Frontend tooling | npm, TypeScript, Vitest |

The optional model interface supports OpenAI-compatible structured assessment.
The default offline mode does not require an API key.

---

## 10. Installation and Running

### Prerequisites

- Docker Desktop or Docker Engine
- Docker Compose v2
- 4 CPU cores and 16 GiB RAM recommended for the full observability profile

### Start the application

```bash
cp .env.example .env
```

Configure the PostgreSQL password, distinct MCP bearer credentials and
Langfuse secrets in `.env`. For a key-free demonstration, leave
`OPENAI_API_KEY` empty.

```bash
docker compose config --quiet
docker compose --profile observability config --quiet
docker compose --profile observability up --build -d
```

| Service | Address |
| --- | --- |
| ClaimSense frontend | http://localhost:5173 |
| ClaimSense API | http://localhost:8000 |
| API documentation | http://localhost:8000/docs |
| Langfuse | http://localhost:3000 |
| API health | http://localhost:8000/health |
| Metrics | http://localhost:8000/metrics |

Complete environment and troubleshooting instructions are in
[SETUP.md](../../SETUP.md).

---

## 11. Development and Verification

### Backend

```bash
uv sync --locked --all-packages
uv run --locked ruff check
uv run --locked mypy
uv run --locked pytest tests -q
```

### Frontend

```bash
cd frontend
npm ci
npm run typecheck
npm run build
npm run test:coverage
```

### Evaluation

```bash
uv run --locked python eval/build_golden_set.py
uv run --locked python eval/harness.py \
  --base-url http://localhost:8000 \
  --out eval/reports/baseline.json
```

PostgreSQL/pgvector and Docker integration tests require the matching disposable
database or Compose environment.

### Observed repository verification

Available verification evidence in the repository reports:

Verified on `work/observability-tracing` @ `1af256e`:

- Python suite: 207 passed and 0 skipped — 206 with `TEST_DATABASE_URL`
  pointed at a disposable pgvector PostgreSQL (migrations 001–010 applied via
  `db/migrate.py`) plus the full Compose startup smoke test
  (`CLAIMSENSE_COMPOSE_SMOKE=1`, key-free stack, auth/triage/approval/replay/
  payout flows);
- frontend: 26 tests passed; coverage 74.89% statements, 70.98% branches,
  62.75% functions and 78.64% lines;
- `uv run --locked ruff check` and `uv run --locked mypy` passed (mypy clean
  on 41 source files);
- `git diff --check` clean; Compose configuration checks passed.

Without `TEST_DATABASE_URL` the same suite reports 169 passed and 38 skipped,
so the PostgreSQL/pgvector integration evidence above depends on a disposable
database being supplied. These results do not claim that every production,
live-model or deployment check has passed.

---

## 12. Repository Evidence

| Evidence area | Location |
| --- | --- |
| Project overview | [README.md](../../README.md) |
| Setup guide | [SETUP.md](../../SETUP.md) |
| Architecture | [docs/architecture.md](../architecture.md) |
| Architecture findings | [docs/architecture-review.md](../architecture-review.md) |
| Product framing | [docs/framing.md](../framing.md) |
| Evaluation protocol | [docs/eval_report.md](../eval_report.md) |
| Offline baseline results | [eval/reports/baseline_offline.json](../../eval/reports/baseline_offline.json) |
| Local Compose release verification | [docs/capstone/evidence/release-local-verify.md](evidence/release-local-verify.md) |
| Unseen-seed offline results | [eval/reports/unseen_seed7_offline.json](../../eval/reports/unseen_seed7_offline.json) |
| Live-model results (gpt-4o-mini, 21 unseen-seed cases) | [eval/reports/unseen_seed7_live21.json](../../eval/reports/unseen_seed7_live21.json) |
| Safety and red-team findings | [docs/redteam.md](../redteam.md) |
| Operations | [docs/ops.md](../ops.md) |
| Technical designs | [docs/capstone/tdd/](../capstone/tdd/) |
| Panel run-of-show (rehearsal pending) | [docs/capstone/demo.md](demo.md) |
| Panel slides outline (rehearsal pending) | [docs/capstone/slides.md](slides.md) |
| Project calibration | [docs/capstone/calibration.md](calibration.md) |

---

## 13. Limitations

ClaimSense is a capstone implementation and demonstration, not a production
insurance decision system.

Current limitations include:

- policy retrieval uses file-backed BM25 data rather than the full pgvector
  target deployment;
- external payout delivery is simulated or pending final reconciliation;
- live-provider evaluation covered 21 unseen-seed cases on gpt-4o-mini and
  live Langfuse traces were verified locally for the triage and payout
  flows; a full live run over the larger golden set, PII-canary export
  evidence and VM deployment remain unverified;
- PostgreSQL/pgvector integration and the Compose smoke flow were verified
  against disposable local infrastructure; worker crash/recovery under
  sustained load and VM deployment remain unverified;
- novel PII formats and injection phrasing may evade regex-based guards;
- infrastructure, secret and image scans require separate tools and CI setup;
- the application uses synthetic claims and policy fixtures;
- the optional model is bounded and assistive; it is never a direct authority
  for write actions;
- the safety and release checkpoint is recorded as blocked in
  [docs/redteam.md](../redteam.md) pending the remaining contract-mapping,
  recovery and scan verification items.

These limitations are disclosed rather than hidden so that reviewers and
users understand the verified boundary of the implementation.

---

## 14. Team

ClaimSense was developed by a six-member team.

| Team member | Contribution areas |
| --- | --- |
| Ahmed Jamal | Team lead; model adapter and cost controls, reviewer authorization and atomic commit, MCP tools and outbox delivery, packaging/operations/release, project presentation |
| Soundararajan Mani | HTTP API and replay |
| Praveen Potdar | Workflow and decision logic |
| Tamil Selvam | Policy retrieval, evaluation metrics, privacy and safety evidence, handler workbench UI |
| Mahesh | PostgreSQL persistence and recovery |
| Swagat | Named in the project acknowledgments; no issue or pull-request record on the project board |

Ownership reflects the merged pull requests and closed capstone issues
[#1](https://github.com/incursionarmorjamal-06/claimsense/issues/1)–[#11](https://github.com/incursionarmorjamal-06/claimsense/issues/11).
Confirm individual presentation responsibilities at the panel checkpoint.

---

## 15. License

ClaimSense is released under the [MIT License](../../LICENSE).
