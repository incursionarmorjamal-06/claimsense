# ClaimSense demo and panel run of show

- **Candidate commit:** `1af256e` on `work/observability-tracing` (3 commits
  ahead of `main`@`7d5b008`; includes mobile intake app, Langfuse generation
  spans and payout tracing). If the panel targets `main`, use `7d5b008` and
  re-verify.
- **Panel-accessible URL:** local Compose stack — http://localhost:5173 (frontend),
  http://localhost:8000 (API), http://localhost:8000/docs (API docs),
  http://localhost:3000 (Langfuse, observability profile). Mobile intake app:
  http://localhost:8091. Compose health verified locally 2026-12-22 @ `1af256e`
  (see [evidence/release-local-verify.md](evidence/release-local-verify.md));
  **VM deployment pending — requires VM access.**
- **Presentation and Q&A duration:** 20 minutes presentation + 15 minutes Q&A
  (provisional agenda below; replace with confirmed handbook timings)
- **Screen-share operator:** Ahmed Jamal (Team Leader)
- **Recorded fallback:** to be recorded from the same candidate commit before
  rehearsal; store under `docs/capstone/recordings/` or shared drive and link
  here once captured
- **Seeded starting state:** default `data/` fixtures; reset via
  `docker compose --profile observability down -v && docker compose --profile
  observability up --build -d`, then re-run `eval/build_golden_set.py` if the
  golden set was regenerated. Verified 2026-12-22: the local Compose volume
  currently holds the **seed-7 / 80-claim** dataset, so bootstrap requires
  `DATA_SEED=7 DATA_CLAIMS=80` env overrides until a `down -v` reset.
- **Evidence links:** [submission.md](submission.md),
  [eval_report.md](../eval_report.md),
  [baseline_offline.json](../../eval/reports/baseline_offline.json),
  [redteam.md](../redteam.md), [ops.md](../ops.md)

| Time | Speaker | Content or action | Evidence or fallback |
| --- | --- | --- | --- |
| 0:00–2:00 | Ahmed Jamal | User problem, intended outcome and success criteria | Approved BRD (`templates/brief.md`) |
| 2:00–5:00 | Praveen Potdar | Architecture and key trade-off: deterministic rules own decisions; model is bounded and assistive | Architecture diagram (`docs/agent-design.mmd`, `docs/system-design.mmd`) |
| 5:00–11:00 | Tamil Selvam | Main journey: select claim → run triage → live SSE workflow → evidence → approve one proposal | Live VM/local demo; recording fallback |
| 11:00–15:00 | Soundararajan Mani | Approval boundary and controlled failure: stale/unauthorized approval rejected, edit creates new version; same-case eval results | Approval tests, `eval/reports/baseline_offline.json` |
| 15:00–18:00 | Mahesh | Safety, cost, traces and deployment: PII guards, outbox/dispatcher, Langfuse profile, Compose ops | `docs/redteam.md`, `docs/ops.md`, Langfuse UI |
| 18:00–20:00 | Ahmed Jamal | Limitations and close: BM25 vs pgvector, simulated payout, blocked safety checkpoint items | `docs/capstone/submission.md` §13 |

| Demo step | Operator and action | Expected response | Evidence or fallback cue |
| --- | --- | --- | --- |
| Main journey | Tamil Selvam: open claims queue, select seeded claim, start triage | Live SSE status events, then result view with decision, cited clauses, payout breakdown | Recording of same flow if SSE stalls; snapshot fallback banner is itself demoable |
| Approval behavior | Soundararajan Mani: approve a COVERED proposal; then attempt stale-version approve | First commit records outcome + audit + outbox receipt; second rejected with no write | API docs `/docs` or MCP tool list if UI slow |
| Controlled failure | Ahmed Jamal: reject or edit-with-note a second proposal; show missing-docs or SIU-routed claim | Rejection/edit produces no unauthorized write; audit trail shows reviewer, versions, note | Pre-seeded NEEDS_INFO or SIU claim in queue |

## Rehearsal record

- Actual timing and feedback: **pending rehearsal**
- Fix or disposition and recheck: pending
- Jamal's readiness decision: **pending** — do not present as approved

## Technical appendix

- Code walkthrough: `docs/architecture.md`, TDD index `docs/capstone/tdd/README.md`
- Run command: `docker compose --profile observability up --build -d` (see `SETUP.md`)
- Approval boundary: `backend/app/approval/`, `mcp_server/server.py` scoped tools
- Representative failure test: stale/unauthorized approval rejection in
  `tests/` approval suite; safe-failure model adapter tests
- Evaluation inputs/results/limitations: `eval/`, `eval/reports/baseline_offline.json`,
  caveats in `docs/eval_report.md` and `docs/redteam.md`
