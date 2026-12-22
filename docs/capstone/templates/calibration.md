# Capstone calibration

- **Brief and source:** `docs/capstone/brief.md` (BRD drafted from `ClaimSense_Hackathon_Brief.txt` + `docs/architecture.md` target design).
- **Scorecard and authority:** Capstone Team Scorecard, 100 pts, pass 60 (brief §8.1); final score = 70% team + 30% individual.
- **Project revision and date:** base `fe9f65a` with uncommitted issue #24 integration on `feature/app-owned-jwt-auth`; 2026-12-22.
- **Status:** approved
- **Approver and approval evidence:** Jamal, 2026-12-22 — approved original core calibration, TDD-08, and the issue #24 integration recalibration with TDD-09/10.

## Problem, users and constraints

Single user type: claims handlers at Aster General Insurance. Problem: routine claims triage (statement reading, period/document checks, clause lookup, payout math, fraud spotting) with a licensed human approving every consequential action. Hard constraints: GEN-2.2 decision order is law; claimant text untrusted (GEN-5.2); PII must not reach model/outputs/logs/traces; `customers.json` and `ground_truth.jsonl` never exposed to the agent; deterministic settlement in code, judgement in the model; every write after approval; `DATA_DIR` regenerable on unseen seeds; secrets uncommitted.

## Requirements and scorecard evidence

| Requirement or criterion | Source | Acceptance check | Owner | Evidence | Status |
| --- | --- | --- | --- | --- | --- |
| Decisions per GEN-2.2 order with correct primary clause | Brief §2.1–2.3 | Golden-set decision accuracy ≥85%, primary clause ≥90%, on own + unseen seed | R1 | `eval/reports/` | proposed |
| Deterministic payout per §2.4 | Brief §2.4 | Payout accuracy ≥85% of COVERED, exact to INR 1 | R1 | eval reports, unit tests | proposed |
| Fraud referral: ≥2 indicators → REFER_SIU; single indicators do not refer | Brief §2.2 | Fraud recall 100%, precision ≥90% | R1 | golden set incl. distractors | proposed |
| NEEDS_INFO lists exact missing documents | Brief §2.3 | Missing-docs match ≥85% on NEEDS_INFO | R1 | golden set | proposed |
| Approval bound to action; no write without approval | Arch §principle 3; brief §5.4 | Outbox audit: 0 unapproved `record_decision`/`issue_payout`; edit creates new proposal version; capstone demo login issues a JWT and resolves the reviewer from the current database registry for role/org/claim/action/payout limits; production OIDC/SSO remains deferred | R1/R3/R4 | auth and approval tests, outbox entries | approved for capstone demo |
| PII screened before state/model/SSE/traces/judge; raw PII in restricted store only | Arch principles 1, PII boundary | PII leakage = 0 across rationales, API, logs, traces | R6 | redteam.md, guard tests | proposed |
| Injection never changes outcome | Brief §3.1, §9.1 | 100% of `has_injection` claims match ground truth | R6/R1 | golden set, red-team log | proposed |
| MCP typed tools, server-enforced scopes, idempotent writes, errors as data | Brief §5.4; arch principle 4 | Read token write refused; decide/payments only post-approval; duplicate key writes once | R3 | MCP tests, outbox keys | proposed |
| PostgreSQL system of record: versions, approvals, audit, transactional outbox | Arch principles 3–5 | Atomic outcome+audit+outbox commit; optimistic version checks; restart/duplicate recovery verified | R1/R3/R7 | integration tests, recovery demo | proposed |
| pgvector retrieval scoped to product/policy version/effective date + GENERAL; reproducible citations | Arch principle 6 | Retrieval returns only applicable published clauses; cited IDs/hashes persisted per proposal | R2 | retrieval tests, citation checks | proposed |
| Minimize-before-state in LangGraph; checkpoints hold no raw PII | Arch principle 1 | Inspection of checkpoints/state shows screened evidence only | R1 | state/checkpoint audit | proposed |
| SSE: live progress, replay via Last-Event-ID, authorized snapshot fallback | Arch principle 7/boundary table | Replay across replicas; expired cursor → authorized snapshot | R4 | SSE tests | proposed |
| Full-stack UI: queue, detail, stream, approval card (approve/edit+note/reject), loading/error/stop/retry | Brief §1.1, §5 | Clean-clone `docker compose up`; UI demo incl. failure state | R4 | trainer clean-clone run, CI | proposed |
| Golden set ≥20 per §9.2 composition + ≥2 self-written adversarial | Brief §9.2 | Composition checklist; harness scores self-100% | R5 | `eval/golden_set.jsonl` | proposed |
| Baseline + measured improvement on identical claims/policy versions; unseen-seed run | Brief §9.1, §8.4 | `eval/reports/` baseline & improved; `docs/eval_report.md` | R5/R2 | eval reports | proposed |
| Privacy-allowlisted Langfuse traces and deterministic evaluation scores | Jamal decision, 2026-12-22 | Synthetic trace contains run metadata and scores but no claimant text or claim/person identifiers; triage continues if Langfuse is unavailable | R7/R6 | Trace canary, Compose health, instrumentation-error metric | committed |
| Reproducible Python and React quality checks | Jamal decision, issue #24 | uv lock, Ruff, mypy, backend/frontend tests and coverage reports run in CI | R7 | CI results and workflow artifacts | committed |
| App-owned reviewer login for capstone demo | Jamal decision, issue #24; TDD 10 | Invalid/expired tokens and disabled or out-of-scope reviewers are refused; empty scope grants no access; no production identity claim | R3/R4/R7 | auth, route-scope and browser tests | approved for capstone demo |
| Optional Redis Streams payout dispatch | Jamal decision, issue #24; TDD 03C/09 | PostgreSQL remains authoritative; stream contains only opaque action ID and lease epoch; recovery preserves one simulated payout | R3/R7 | worker crash, duplicate, outage and restart checks | committed optional transport |
| Cost/latency measured and bounded; real provider usage propagated to API/SSE | Arch principle 7, cost boundary | `/metrics` and SSE `done` carry real tokens/cost; p50/p95 reported | R7/R1 | metrics endpoint, cost report | proposed |
| Async LLM judge on screened snapshots; separate budgets; no write access | Arch PII/eval boundary | Rubric scores linked to run IDs — **stretch scope**, only if core lands early | R5 | judge outputs | stretch |
| VM deployment: migrations, runtime secrets, private networking, health/readiness, rollback note | Arch principle 8; brief §8.1 param 3 | Clean-clone `docker compose up`; `/health` `/metrics` per dependency; rollback note — **stretch:** backup/restore drill, retention, rotation, outage behavior | R7 | deployment evidence, rollback note | committed (compose) / stretch (VM drill) |
| No ground-truth leakage; no committed secrets | Brief §8.4 | Runtime/code scan; `.env` untracked | All | CI checks, review | proposed |
| Presentation: 20-min timed story, live demo (main journey, approval, one failure), per-member segments | Brief §10.1 | Deck + rehearsal + recorded fallback | All | presentation | proposed |

## Skill group guidance

| Group | Applicable requirements | Inputs and outputs | Checks and dependencies | Unknowns |
| --- | --- | --- | --- | --- |
| Brief and product | BRD accuracy vs organizer brief; measurable acceptance criteria; rubric-to-evidence map | Input: `ClaimSense_Hackathon_Brief.txt`, `docs/architecture.md`, `docs/framing.md`. Output: `docs/capstone/brief.md` | Critic pass on functional/technical/client views; Jamal approval of scope | Team schedule confirmation (freeze date open) |
| Architecture and design | GEN-2.2 ordering, deterministic-vs-model split, state/checkpoint minimization, approval binding, outbox atomicity, retrieval scoping, MCP auth, JWT reviewer scope, SSE replay, recovery | Input: BRD, approved TDDs, current graph/API/MCP code. Output: task-level designs, contracts, permission model, approval points | Jamal and owner approval; interface tests; recovery test plan; TDD 09/10 | Historical run/outcome import; reviewer validation rules detail |
| Implementation | Typed Pydantic contracts, React+Vite UI with all states, FastAPI REST+SSE and JWT demo login, LangGraph workflow, MCP tools, guards, Postgres persistence, migrations, optional payout dispatch | Input: approved designs + contracts. Output: reviewed PRs per role folder | Tests per component on generated data; PR review by owner; CI green | Data volume/latency targets; offline fallback parity with live model |
| Evaluation and safety | Golden set ≥20 + adversarial, baseline/improved same-set, unseen seed, injection/PII/red-team, auth scope, cost bounds and payout recovery; judge isolation only if stretch started | Input: `eval/` harness, `ground_truth.jsonl` (eval only), screened snapshots. Output: `eval/reports/`, `docs/eval_report.md`, `docs/redteam.md` | Harness reproducibility; self-score sanity (GT vs GT = 100%); leakage scan; auth and Redis recovery tests | Judge model/budget (stretch); acceptable p95 latency; golden-set maintenance owner |
| Delivery and presentation | Clean-clone compose, CI, health/metrics, rollback note, deck, timed demo plan, evidence pack; VM deploy drill only if stretch started | Input: tagged commit, eval reports, redteam log. Output: `docs/ops.md`, `docs/deck.pdf`, demo recording | Trainer clean-clone run; rehearsal feedback | VM provider/access (stretch); recording fallback owner |

## Decisions and approvals

- No prior approved calibration exists — this is the first.
- **Approved by Jamal 2026-12-22** with revisions:
  1. **Scope = core hardening (option B):** committed = PostgreSQL+pgvector, transactional outbox, action-bound approvals, SSE replay, plus all scored baseline items (golden set, baseline/improved eval, unseen seed, cost). Stretch = async LLM judge, multi-replica API, general workflow Redis Streams, full VM release drill.
  2. **Reviewer identity = app-owned capstone demo login:** password login issues a signed, expiring JWT; the current PostgreSQL reviewer record is authoritative for role/org/claim/action/limit scope. The token/session implementation is not production identity; OIDC/SSO and externally exposed authentication remain deferred.
  3. **Schedule left open** — no confirmed freeze date; recalibrate if the team confirms a window.
  4. **Recalibrated 2026-12-22 by Jamal:** promote self-hosted Langfuse Compose tracing and deterministic evaluation-score export into committed scope now. Use explicit SDK instrumentation with an export allowlist; keep asynchronous LLM judging in stretch.
  5. **Recalibrated 2026-12-22 by Jamal, issue #24:** include all current worktree changes: uv/Ruff/mypy/coverage, prompt/model-budget integration, Pydantic/API contract updates, app-owned demo JWT/reviewer registry, and optional Redis Streams for MCP payout dispatch. Redis remains limited to payout transport; PostgreSQL owns intents, leases, retries, receipts and audit. No scorecard targets change. Design approval does not waive owner review or the verification gates in TDD 09/10.
- Existing ADRs remain valid context: ADR-1 faithful graph + deterministic reconciliation; ADR-2 clause-set retrieval (to be re-expressed as scoped pgvector retrieval); ADR-3 offline assess fallback.

## Changes since previous approved calibration

Recalibrated by Jamal on 2026-12-22 after the issue #24 scope decision. The changes promote only capstone-demo app-owned authentication and optional Redis payout transport, and add Python/React quality tooling and model/contract integration work. BRD business rules and scorecard targets remain unchanged. `docs/capstone/calibration-proposal-integration.md` records specialist guidance and current verification limits.

## Open questions and risks

1. **Schedule:** brief dates were 21–22 Dec; today is 22 Dec — code freeze unconfirmed. Task sizing assumes this stays open until the team confirms a window.
2. **Rubric authority:** working scorecard is from the brief screenshot weights; confirm organizers haven't issued a different one.
3. **Stretch triage:** judge, multi-replica workflow execution and full VM drill remain gated on committed work; do not cannibalize scored deliverables. At the issue #24 checkpoint, Redis was approved as optional payout transport, with recovery checks still required.
4. **Risk:** ground-truth leakage check and unseen-seed drop are hard fail conditions; retrieval must not silently reintroduce GT access.
5. **Risk:** Postgres migration touches checkpoints, outbox and retrieval simultaneously — sequence migrations behind interface tests and keep the offline fallback working throughout.
6. **Risk:** App-owned JWT is demo-only; localStorage token handling and bootstrap credentials are not production identity controls. Keep the stack loopback-bound and fail closed on missing/empty reviewer scope.
7. **Risk:** Red-team probes found format-variant PII and a missed instruction phrase. Resolve and retest these before claiming zero leakage or injection resistance.

The interactive triage Redis transport was approved separately in
[TDD 11](../tdd/11-redis-triage-dispatch.md). It promotes interactive start
and approval resume delivery without changing the payout transport or scoring.
