# Proposed calibration — post-merge demo runtime state

**Status:** Proposed — pending Jamal approval.
**Baseline:** Approved calibration in `docs/capstone/templates/calibration.md`
(Jamal, 2026-12-22) and the approved Pydantic-contract addendum in
`docs/capstone/calibration.md`.
**Candidate revision:** `7d5b008` on `main`-line history (merge of PR #29,
`work/demo-runtime`), clean worktree. Supersedes the "uncommitted worktree"
framing of the 2026-12-22 proposals — the issue #24 scope is now committed.
**Source limitation (unchanged):** the original organizer brief and scorecard
files are still not in this checkout; the approved BRD, calibration, TDDs and
current project state remain the available authority.

## What changed since the approved calibration

The approved calibration was written against `fe9f65a` plus an uncommitted
worktree. Since then the following merged:

- **PR #25** (`feature/app-owned-jwt-auth`): app-owned reviewer login, signed
  expiring JWT, PostgreSQL reviewer registry, React login — implements approved
  TDD-10 for the capstone demo.
- **PR #28** (`issue-26-handler-workbench`): durable approvals and simulated
  payouts wired into the demo runtime and handler UI.
- **PR #29** (`work/demo-runtime`): agent execution split into a dedicated
  worker, `api` renamed to `backend`, SSE stream-closing fix, hybrid ranking
  for scoped policy retrieval, policy-clause prioritization using verified
  claim facts, production-compose test isolation.
- **Redis payout dispatch hardened** (PR #25 series): publishes only
  `{action_id, lease_epoch}`, validates structured MCP results and PostgreSQL
  state before acknowledgment, falls back to direct dispatch on publish
  failure (approved optional transport per TDD-09; PostgreSQL remains
  authoritative).
- **Safety fixes verified in `docs/redteam.md` follow-ups:** simulated auth
  off by default, empty reviewer scope fails closed, evaluation triage gated
  behind `CLAIMSENSE_PROFILE=evaluation`, PII redaction extended to
  hyphenated phone/Aadhaar and case-insensitive PAN, instruction-override
  phrase flagged, active graph now calls the budgeted async model adapter
  with spend reservation and safe failure.

No BRD business rules, scorecard targets, approval policy or runtime
architecture changed. This proposal records evidence status only; it does not
approve any new scope.

## Requirements and scorecard evidence — status refresh

| Requirement or criterion | Evidence now present | Remaining gap |
| --- | --- | --- |
| App-owned reviewer login (approved for demo) | Merged auth, registry, route-scope and browser tests; Compose smoke exercises authenticated triage, revised proposal and rejection | Route-level disabled-user/thread-ownership tests noted as still needed in redteam log |
| Golden set ≥20 | `eval/golden_set.jsonl` — 22 cases built | Composition checklist vs brief §9.2 to be confirmed by R5 |
| Baseline vs final, same set | `eval/reports/baseline_offline.json` — 22 offline cases, 100% on defined metrics | **Offline/mock only.** No live-provider baseline, no improved-candidate run, no unseen-seed run (`data-seed7` protocol documented but not executed) |
| Citation validity | Scorer now checks policy revision + content hash | Offline run reported **0.0 citation validity** because local fixtures lack `policy_version`; provenance-backed citation evidence still owed |
| PII / injection guardrails | Regex screening extended; guard and canary fixtures pass; instruction-like flagging added | Live boundary canaries across model request, SSE, logs and exports not run; novel format/phrase variants remain a recorded limitation |
| Safety findings SEC-01/02, GR-01, PII-01, INJ-01 | Fixes implemented and covered by tests per redteam follow-up | Independent re-verification on the merged candidate recommended |
| MCP scopes, idempotent writes, outbox | Scope enforcement, duplicate-key and approval-gated writes tested; Compose smoke covers approval→commit path | Worker crash/restart, Redis outage/duplicate/stale-epoch recovery not yet exercised live |
| Quality gates | `uv lock`, Ruff, mypy, 147 Python tests (32 skipped: need PostgreSQL/pgvector or Docker), frontend 17 tests + coverage — all reported passing on the candidate | 32 skips mean DB integration unverified locally; no dependency/secret/image scanner configured in CI |
| Deployment | `docs/ops.md` documents clean-clone Compose, observability profile, health/metrics; loopback-bound ports | Trainer clean-clone run and rollback note evidence still owed; full VM drill remains stretch |

## Specialist guidance delta

| Group | Guidance | Checks and dependencies |
| --- | --- | --- |
| Brief and product | No scope change. The demo runtime is implementation of the approved journey, not a new outcome. Scorecard weights unchanged pending organizer confirmation. | Jamal approval of this status refresh; organizer brief/scorecard files still absent |
| Architecture and design | Approved TDD-09/10 are now implemented in merged code. Hybrid retrieval and verified-claim-fact clause prioritization (PR #29) should be recorded as the current retrieval behavior; pgvector migration remains open target work. Worker split changes deployment topology — update ops/runbook assumptions accordingly. | TDD-owner review sign-off on merged diffs still open; architecture docs (`docs/architecture.md`) predate the worker split and may need a refresh note |
| Implementation | Treat `7d5b008` as the integration baseline. Remaining contract work: none outstanding per redteam log's version-mapping fix, but confirm `examples.json` parity after integer-version mapping. | Keep file-ownership boundaries for any further changes |
| Evaluation and safety | Priority order for remaining evidence: (1) live-provider or recorded baseline+improved pair on the 22-case golden set, (2) unseen-seed run, (3) live PII/injection boundary canaries, (4) DB/Compose integration suite unskipped, (5) Redis/worker recovery checks, (6) dependency/secret/image scans. Safety checkpoint stays **blocked** until these land. | Do not claim scorecard metrics from the offline report alone; citation validity must be re-measured with versioned policy fixtures |
| Delivery and presentation | Compose stack, health/metrics and ops docs exist. Demo runtime now has durable approvals and simulated payouts — rehearsal should exercise approve/edit/reject and one failure path. | Clean-clone trainer run, rollback note, deck and timed plan still owed; VM drill remains stretch |

## Proposed calibration edits (on approval)

1. Update `templates/calibration.md` revision line to `7d5b008`, mark
   issue #24 items committed, and refresh requirement statuses above.
2. Record PRs #25/#28/#29 and the red-team fix verification as approval
   evidence where Jamal confirms.
3. Keep stretch/deferred boundaries unchanged: async LLM judge,
   multi-replica API, pgvector migration completion, full VM release drill,
   production auth.
4. Keep the safety checkpoint blocked; list the six evidence items above as
   the gate.

## Approval boundary

This proposal records observed state and recommends status changes only. It
does not approve new scope, amend TDDs, or certify the merged code. Jamal's
approval is required before `templates/calibration.md` is updated; TDD-owner
review of merged cross-owner diffs remains a separate open item.
