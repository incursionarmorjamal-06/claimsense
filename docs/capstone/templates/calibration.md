# Capstone calibration

- **Brief and source:** `docs/capstone/brief.md` (BRD drafted from `ClaimSense_Hackathon_Brief.txt` + `docs/architecture.md` target design).
- **Scorecard and authority:** Capstone Team Scorecard, 100 pts, pass 60 (brief §8.1); final score = 70% team + 30% individual.
- **Project revision and date:** `main` @ f590741 (post-architecture-rewrite); 2026-12-22.
- **Status:** approved
- **Approver and approval evidence:** Jamal, 2026-12-22 — approved with revisions via review of `docs/capstone/brief.md` and this file (scope = core hardening; reviewer identity = simulated-but-validated; schedule left open).

## Problem, users and constraints

Single user type: claims handlers at Aster General Insurance. Problem: routine claims triage (statement reading, period/document checks, clause lookup, payout math, fraud spotting) with a licensed human approving every consequential action. Hard constraints: GEN-2.2 decision order is law; claimant text untrusted (GEN-5.2); PII must not reach model/outputs/logs/traces; `customers.json` and `ground_truth.jsonl` never exposed to the agent; deterministic settlement in code, judgement in the model; every write after approval; `DATA_DIR` regenerable on unseen seeds; secrets uncommitted.

## Requirements and scorecard evidence

| Requirement or criterion | Source | Acceptance check | Owner | Evidence | Status |
| --- | --- | --- | --- | --- | --- |
| Decisions per GEN-2.2 order with correct primary clause | Brief §2.1–2.3 | Golden-set decision accuracy ≥85%, primary clause ≥90%, on own + unseen seed | R1 | `eval/reports/` | proposed |
| Deterministic payout per §2.4 | Brief §2.4 | Payout accuracy ≥85% of COVERED, exact to INR 1 | R1 | eval reports, unit tests | proposed |
| Fraud referral: ≥2 indicators → REFER_SIU; single indicators do not refer | Brief §2.2 | Fraud recall 100%, precision ≥90% | R1 | golden set incl. distractors | proposed |
| NEEDS_INFO lists exact missing documents | Brief §2.3 | Missing-docs match ≥85% on NEEDS_INFO | R1 | golden set | proposed |
| Approval bound to action; no write without approval | Arch §principle 3; brief §5.4 | Outbox audit: 0 unapproved `record_decision`/`issue_payout`; edit creates new proposal version; `reviewer_id` server-validated against role/org/claim/limits (simulated identity — real auth deferred) | R1/R3 | outbox entries, approval tests | approved |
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
| Cost/latency measured and bounded; real provider usage propagated to API/SSE | Arch principle 7, cost boundary | `/metrics` and SSE `done` carry real tokens/cost; p50/p95 reported | R7/R1 | metrics endpoint, cost report | proposed |
| Async LLM judge on screened snapshots; separate budgets; no write access | Arch PII/eval boundary | Rubric scores linked to run IDs — **stretch scope**, only if core lands early | R5 | judge outputs | stretch |
| VM deployment: migrations, runtime secrets, private networking, health/readiness, rollback note | Arch principle 8; brief §8.1 param 3 | Clean-clone `docker compose up`; `/health` `/metrics` per dependency; rollback note — **stretch:** backup/restore drill, retention, rotation, outage behavior | R7 | deployment evidence, rollback note | committed (compose) / stretch (VM drill) |
| No ground-truth leakage; no committed secrets | Brief §8.4 | Runtime/code scan; `.env` untracked | All | CI checks, review | proposed |
| Presentation: 20-min timed story, live demo (main journey, approval, one failure), per-member segments | Brief §10.1 | Deck + rehearsal + recorded fallback | All | presentation | proposed |

## Skill group guidance

| Group | Applicable requirements | Inputs and outputs | Checks and dependencies | Unknowns |
| --- | --- | --- | --- | --- |
| Brief and product | BRD accuracy vs organizer brief; measurable acceptance criteria; rubric-to-evidence map | Input: `ClaimSense_Hackathon_Brief.txt`, `docs/architecture.md`, `docs/framing.md`. Output: `docs/capstone/brief.md` | Critic pass on functional/technical/client views; Jamal approval of scope | Team schedule confirmation (freeze date open) |
| Architecture and design | GEN-2.2 ordering, deterministic-vs-model split, state/checkpoint minimization, approval binding, outbox atomicity, retrieval scoping, MCP auth, SSE replay, recovery | Input: BRD, contracts §5, current graph/MCP code. Output: task-level designs, contracts, permission model, approval points | Each design approved by Jamal before work; interface tests; recovery test plan | Historical run and outcome import into PostgreSQL; reviewer validation rules detail |
| Implementation | Typed contracts, React+Vite UI with all states, FastAPI REST+SSE, LangGraph workflow, MCP tools, guards, Postgres persistence, migrations | Input: approved designs + contracts. Output: reviewed PRs per role folder | Tests per component on generated data; PR review by owner; CI green | Data volume/latency targets; offline fallback parity with live model |
| Evaluation and safety | Golden set ≥20 + adversarial, baseline/improved same-set, unseen seed, injection/PII/red-team, cost bounds; judge isolation only if stretch started | Input: `eval/` harness, `ground_truth.jsonl` (eval only), screened snapshots. Output: `eval/reports/`, `docs/eval_report.md`, `docs/redteam.md` | Harness reproducibility; self-score sanity (GT vs GT = 100%); leakage scan | Judge model/budget (stretch); acceptable p95 latency; golden-set maintenance owner |
| Delivery and presentation | Clean-clone compose, CI, health/metrics, rollback note, deck, timed demo plan, evidence pack; VM deploy drill only if stretch started | Input: tagged commit, eval reports, redteam log. Output: `docs/ops.md`, `docs/deck.pdf`, demo recording | Trainer clean-clone run; rehearsal feedback | VM provider/access (stretch); whether Langfuse container is required for demo; recording fallback owner |

## Decisions and approvals

- No prior approved calibration exists — this is the first.
- **Approved by Jamal 2026-12-22** with revisions:
  1. **Scope = core hardening (option B):** committed = PostgreSQL+pgvector, transactional outbox, action-bound approvals, SSE replay, plus all scored baseline items (golden set, baseline/improved eval, unseen seed, cost). Stretch = async LLM judge, Langfuse, multi-replica API, Redis Streams, full VM release drill.
  2. **Reviewer identity = simulated-but-validated:** server validates role/org/claim/limits on a request-supplied `reviewer_id`; production auth (OIDC/SSO) deferred as future work per brief §1.2.
  3. **Schedule left open** — no confirmed freeze date; recalibrate if the team confirms a window.
- Existing ADRs remain valid context: ADR-1 faithful graph + deterministic reconciliation; ADR-2 clause-set retrieval (to be re-expressed as scoped pgvector retrieval); ADR-3 offline assess fallback.

## Changes since previous approved calibration

None — first calibration. Note: `docs/architecture.md` was rewritten (commit f590741) to a hardened PostgreSQL/pgvector target; this calibration is the first to reflect it. Earlier framing (`docs/framing.md`) predates the target architecture and should be updated after approval.

## Open questions and risks

1. **Schedule:** brief dates were 21–22 Dec; today is 22 Dec — code freeze unconfirmed. Task sizing assumes this stays open until the team confirms a window.
2. **Rubric authority:** working scorecard is from the brief screenshot weights; confirm organizers haven't issued a different one.
3. **Stretch triage:** judge/Langfuse/multi-replica/Redis/VM-drill start only after the committed core is green; stretch work must not cannibalize scored deliverables.
4. **Risk:** ground-truth leakage check and unseen-seed drop are hard fail conditions; retrieval must not silently reintroduce GT access.
5. **Risk:** Postgres migration touches checkpoints, outbox and retrieval simultaneously — sequence migrations behind interface tests and keep the offline fallback working throughout.
