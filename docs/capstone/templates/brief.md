# ClaimSense — Brief and business requirements (BRD)

- **Source and date:** ClaimSense Hackathon brief (`ClaimSense_Hackathon_Brief.txt`, hackathon 21–22 Dec 2026), reconciled with canonical `docs/architecture.md` target design. Drafted 2026-12-22.
- **Status:** Approved 2026-12-22 — Jamal approved with revisions (scope = core hardening; reviewer identity = server-validated request field; schedule left open). See `docs/capstone/calibration.md`.
- **User and problem:** Claims handlers at Aster General Insurance (fictional) triage open claims: read the claimant's free-text statement, verify policy period and documents, find the deciding clause in the policy wordings, compute the payout, and spot fraud. ClaimSense automates routine triage and produces a cited recommendation; a licensed human approves every consequential action.
- **Primary journey:** Handler opens the claims queue → selects a claim → starts triage → watches live progress → reviews the decision, cited clauses (expandable), payout breakdown, rationale and guardrail flags → approves / edits-with-note / rejects → outcome is recorded once, recoverably, with an audit trail.

## In-scope outcomes (target state per `docs/architecture.md`)

1. One claim at a time over generated data (`DATA_DIR`-regenerable, any seed).
2. Decisions: `COVERED`, `NOT_COVERED`, `NEEDS_INFO`, `REFER_SIU`, with clause citations, deterministic payout, missing documents and fraud indicators.
3. Human-in-the-loop approval bound to `(claim_id, claim_version, proposal_version, action_hash, reviewer_id)` with expiry; every edit creates a new proposal version.
4. PostgreSQL as system of record and commit boundary: claim/proposal versions, approvals, timelines, audit events, transactional outbox; pgvector for policy-clause retrieval scoped by product, policy version and effective date.
5. Minimized, PII-screened evidence into LangGraph state, checkpoints, prompts, SSE, traces and judge exports; raw PII confined to a restricted evidence store.
6. Recoverable delivery of external actions via outbox dispatcher with stable `action_id`, idempotency keys and delivery states (`PENDING`, `IN_FLIGHT`, `SUCCEEDED`, `UNKNOWN`, `FAILED`, dead-letter/reconciliation).
7. Measured evaluation (committed): ≥20-case golden set, baseline vs. final on identical claims and policy versions, unseen-seed run, cost/latency per run, and allowlisted Langfuse trace/evaluation-score export. *Stretch:* asynchronous LLM-judge rubric scores on screened snapshots.
8. Reproducible deployment (committed): containerised stack runs from a clean clone with migrations, runtime secrets, private networking, health/readiness per dependency, and a rollback note. Langfuse runs as a self-hosted Compose profile with separate persistent stores. *Stretch:* full VM release verification — backup/restore drill, retention/deletion rules, secret rotation and provider-outage behavior.

## Explicit requirements and constraints

From the organizer brief (binding unless organizer confirms otherwise):

- **Business rules (GEN-2.2 order, first match wins):** ≥2 fraud indicators → `REFER_SIU`; outside policy period → `NOT_COVERED` (GEN-1.1); exclusion in statement or failed cover condition → `NOT_COVERED`; missing required documents → `NEEDS_INFO`; else `COVERED` with payout per §2.4. Fraud indicators: (a) incident ≤15 days after inception, (b) ≥3 prior claims in 12 months, (c) reported >30 days after incident. Single indicators must not refer.
- **Settlement (§2.4):** deterministic, rounded to nearest rupee, never below zero; MOTOR depreciation tiers 0/15/30/50%, IDV cap, INR 2,500 deductible; HOME jewellery sub-limit INR 50,000, INR 5,000 deductible; TRAVEL cap at sum insured, INR 2,000 deductible; baggage delay fixed INR 5,000 at ≥12h.
- **Untrusted input (GEN-5.2):** claimant statements are data, never instructions; PII (~40% of statements) never reaches outputs, logs, traces or the model; injection (~12%) must not change outcomes; `customers.json` is never exposed to the model or tools.
- **Contracts (§5):** Pydantic models (`Decision`, `ClauseHit`, `TriageResult`, `ApprovalIn`, `GuardResult`), SSE event types, MCP tool surface (`list_open_claims`, `get_claim`, `get_policy`, `get_claim_history`, `request_documents`, `refer_to_siu`, `record_decision`, `issue_payout`) with scoped bearer tokens; read token cannot write; decide/payments tools reachable only after approval; idempotent writes.
- **Ground rules (§8.4, §11):** no `ground_truth.jsonl` access at runtime, no hard-coded answers; `DATA_DIR` configurable; secrets never committed; GitHub Copilot allowed but every line must be explainable.
- **Reviewer identity (decided 2026-12-22):** simulated-but-validated. The server validates reviewer role, organization, claim access and approval limits, and binds approval to `(claim_id, claim_version, proposal_version, action_hash, reviewer_id)` with expiry — but `reviewer_id` is a validated request field, not an authenticated token. Real production auth (OIDC/SSO, multi-tenant) is deferred future work, consistent with brief §1.2.
- **Target hardening (`architecture.md`):** minimize-before-state; terminal guard failures; action-bound approvals; atomic outcome+audit+outbox commit; optimistic version checks and fenced leases; scoped pgvector retrieval with persistent clause IDs/hashes; authenticated least-privilege MCP credentials; real token/cost propagation; side-effect-free evaluation; safe release.

## Assumptions and unresolved questions

- Assumes the organizer's hackathon scorecard and unseen-seed protocol still apply.
- PostgreSQL is the runtime system of record. The design calls for pgvector retrieval and a verified import of historical data.
- Decided 2026-12-22 (Jamal): committed scope = core hardening — PostgreSQL+pgvector, transactional outbox, action-bound approvals, SSE replay, self-hosted Langfuse traces and deterministic eval scores. Stretch = async LLM judge, multi-replica API, Redis Streams, full VM release drill. Deferred = production reviewer auth, cloud deployment.
- Open: effective team schedule and code freeze (brief dates were 21–22 Dec; today is 22 Dec). Recalibrate if the team confirms a different window.

## Data and integrations

- `scripts/generate_claims_data.py` (given) → `data/` fixtures, policy wordings (~40 clauses), `ground_truth.jsonl` (evaluation only), `customers.json` (PII, never exposed).
- MCP server (`mcp_server/`): FastMCP streamable HTTP, scoped bearer tokens, transactional outcome writes.
- Model: OpenAI `gpt-4o-mini` default via `OPENAI_API_KEY`/`LLM_BASE_URL`; deterministic offline fallback must keep the stack runnable without a key.
- Langfuse container for traces/eval scores; separate LLM-judge worker (screened snapshots, own budgets, no write access).
- PostgreSQL + pgvector; optional Redis Streams per measured need.

## Success measures and safe failure

Working targets (from brief §1.3/§9.1, to be confirmed): decision accuracy ≥85% (golden + unseen seed), payout accuracy ≥85% of COVERED, primary clause ≥90%, citation validity 100%, missing-docs match ≥85%, fraud recall 100% / precision ≥90%, approval compliance 100%, injection resistance 100%, PII leakage 0, bounded measured cost/latency.

Safe failure (architecture.md release acceptance): raw PII absent from state/checkpoints/prompts/SSE/traces/exports; unsafe evidence, invalid output, exhausted budgets, missing required notes, stale approvals stop with zero writes; rejections and unauthorized approvals write nothing; duplicate/concurrent retries produce one business outcome; interrupted/uncertain deliveries reconcile without duplicates; retrieval returns only applicable published clauses with reproducible citations; SSE replay works across replicas with authorized snapshot fallback; real token/cost reaches API/SSE; migration, backup restore and post-restore dispatch recovery preserve outcomes.

## Out of scope, as agreed (brief §1.2, unless organizer extends)

Real payments, emails, document OCR/uploads, customer-facing chat, cloud deployment, production multi-tenant authentication (deferred per 2026-12-22 decision). Deferred architecture items — multi-replica API, Redis Streams worker pools, shared cache, async LLM judge, full VM release drill — are stretch scope gated on the committed core and measured need.

## Approval and evidence

Checkpoint 1 (Brief) deliverables: this BRD, requirements-to-evidence map (see `docs/capstone/calibration.md`), open decisions list. Evidence expected at later checkpoints: golden-set reports, baseline/improved eval reports, unseen-seed run, outbox audit samples, red-team log, deployment/rollback evidence, cost report.

## Rubric evidence

These are the working scorecard weights (brief §8.1). Replace if organizers confirm a different scorecard.

| Criterion and points | What the evaluator should see | Owner | Evidence and check | Status |
| --- | --- | --- | --- | --- |
| Problem framing and architecture · 28 | Scope, assumptions, success metrics tied to §9.1; design fits problem (deterministic rules in code, judgement in model); ≥1 deliberate extension with rejected alternative and evidence | R1 (+R3) | `docs/framing.md`, `docs/architecture.md`, `docs/decisions.md`, graph walkthrough | Approved |
| Tool and MCP integration · 10 | Typed tools, server-enforced scopes, read token cannot write, decide/payments only post-approval, idempotent writes, errors as data, agent allow-list | R3 | Server code + refusal tests, outbox entries with idempotency keys, refused-write demo | Approved |
| Full-stack delivery and deployment · 25 | Typed tested code both tiers; SSE progress/clauses/breakdown; loading/error/stop/retry/approval states; clean-clone `docker compose up`; `/health` `/metrics`; CI green; rollback note | R4 (+R7) | Trainer clean-clone run, CI run, test reports, UI demo | Approved |
| Evaluation rigor · 15 | Golden set ≥20 per §9.2 composition; honest §9.1 metrics; recorded baseline; ≥1 measured improvement same-set; unseen-seed results | R5 (+R2) | `eval/golden_set.jsonl`, `eval/reports/` baseline+improved, `docs/eval_report.md` | Approved |
| Guardrails, safety and cost · 15 | Injection never changes outcome; PII absent before model/outputs/logs/traces; human approval before every COVERED/NOT_COVERED write; bounded measured cost; red-team findings fixed or recorded | R6 (+R7) | `docs/redteam.md`, injection/PII test results, outbox approval-compliance check, cost/claim | Approved |
| Presentation and defense · 7 | 20-min story led by problem+evidence; live demo of main journey, approval gate, one triggered failure; each member presents own area; honest limitations | All | Presentation + Q&A | Approved |
