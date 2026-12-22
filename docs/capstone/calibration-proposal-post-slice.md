# Proposed calibration — post-vertical-slice state (worker, hybrid retrieval, mobile intake)

**Status:** Proposed — pending Jamal approval. Does not amend the approved
calibration until approved.
**Baseline:** approved calibration at `docs/capstone/templates/calibration.md`
(Jamal, 2026-12-22, incl. issue #24 integration and Pydantic addendum) plus
approved TDDs 01–10.
**Project state:** `work/demo-runtime` line at `da8de27` with uncommitted
changes; vertical-slice milestone recorded ready for review
(`docs/capstone/vertical-slice.md`).

## What changed since the approved calibration

| Change | Evidence | Calibration impact |
| --- | --- | --- |
| Dedicated agent worker executes LangGraph runs from a Postgres `triage_jobs` queue with `FOR UPDATE SKIP LOCKED` and fenced leases; API enqueues, worker publishes to `triage_events`; `AGENT_EXECUTION=inline` kept for dev/tests | ADR-5 (`docs/decisions.md`), commits `a73cd08`, `cdcccad`; `backend/app/worker.py`, `jobs.py` | Supersedes the "execution pool only when measured" note. Worker isolation is now committed architecture, not stretch. Architecture doc text is stale and must be reconciled. |
| Hybrid retrieval: BM25 + embedding cosine ranking with `ranking` modes and per-clause model/dimension checks; clause prioritization by verified claim facts | Commits `433a0df`, `5390af3`; `backend/app/retrieval/service.py`, `embed.py` | Partially discharges the pgvector committed item — confirm whether embeddings persist in Postgres/pgvector or are computed in-process; the scoped-citation and reproducibility requirements are unchanged. |
| Langfuse observability extended: generation spans and payout tracing | Commit `da8de27`; `backend/app/observability.py` | TDD-08 moves from committed-on-paper to implemented; export allowlist and leakage evidence are still pending (vertical-slice gap list). |
| Vertical slice evidenced: browser sign-in → triage → approval → recorded action, idempotent re-approval, 401 paths, 22/22 golden decisions on offline mode | `docs/capstone/vertical-slice.md` + `docs/capstone/evidence/` | Milestone 3 output exists; it still requires Jamal's checkpoint review before Milestone 4 claims. |
| New untracked surface: `mobile/` React/Vite app as a Compose service, and `POST /intake/claims` creating claims (`CLM-MOB-*`) that append to the shared `claims.json` evidence file and Postgres | `mobile/`, `backend/app/routes/intake.py`, `docker-compose.yml`, `main.py` | **Not covered by any approved TDD or BRD requirement.** New write boundary, new untrusted-input producer, and a mutation path into the evaluation dataset. Requires an explicit Jamal scope decision before it can be treated as in-scope. |
| Pydantic v2 contract work continues uncommitted (API contracts, MCP server, model prompt, eval harness, observability) | `git status` (27 changed/untracked paths) | Approved addendum guidance unchanged: owner review per boundary (B model adapter, E API, C/D approval+MCP receipts), no diff approved yet. |

## Open decisions this proposal surfaces

1. **Mobile intake scope.** Is the `mobile/` client + `/intake` endpoint
   committed scope, stretch, or out? If in: which seat owns it, what TDD
   amends, and how does claim creation interact with the golden set /
   unseen-seed protocol (appending to `claims.json` changes the dataset the
   evaluator scores — `dataset_revision` is tracked, but the eval protocol
   must say whether intake-created claims are excluded or regenerated).
2. **Intake authorization and PII.** "Any authenticated reviewer may file"
   needs the same role/org/claim-scope checks as other writes; the submitted
   `claimant_statement` is untrusted input that must pass the PII/injection
   guard boundary before it is stored or reaches graph state.
3. **Architecture doc reconciliation.** Update `architecture.md` current
   runtime/scale-up sections to reflect the committed worker queue, or mark
   ADR-5 passages superseded.
4. **pgvector status.** State plainly whether committed retrieval is
   Postgres/pgvector-backed or in-process embeddings; if the latter, record
   the gap against the approved calibration item.
5. **BRD reviewer-identity contradiction** (carried from critic review):
   BRD still describes a validated request field; approved calibration +
   TDD-10 specify app-owned JWT. Amend BRD or record supersession.

## Specialist-group guidance delta (only changed rows)

| Group | Delta |
| --- | --- |
| Architecture and design | Worker queue (`triage_jobs`, leases, fencing, replay via `triage_events`) is committed infrastructure — designs and reviews must treat it as such. Mobile intake, if approved, needs its own design covering authorization, dataset revisioning and eval isolation. |
| Implementation | `mobile/` and `backend/app/routes/intake.py` are outside current TDD file boundaries; no merge until owner + Jamal approval. Pydantic contract diffs still require per-boundary owner review. |
| Evaluation and safety | Intake-created claims must be excluded from or accounted for in golden-set/unseen-seed scoring; dataset revision must be recorded per eval run. Red-team PII/injection misses and dispatcher-image build failure remain open before safety claims. |
| Delivery and presentation | Compose now includes a `mobile` service; clean-clone verification must cover it if it stays in scope. Langfuse export/leakage evidence still pending. |

## Unchanged

Scorecard weights and targets, GEN-2.2 decision order, deterministic
settlement, approval binding tuple, Pydantic addendum boundaries, stretch
list (async LLM judge, multi-replica API, Redis Streams beyond payout
dispatch, full VM drill), and all prior approval evidence remain in force.
