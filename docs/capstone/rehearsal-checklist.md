# ClaimSense rehearsal checklist

Candidate: `1af256e` on `work/observability-tracing`.
Agenda: 20 min presentation + 15 min Q&A (provisional — replace with confirmed
handbook timings). Run of show: [demo.md](demo.md). Local dry-run evidence:
[evidence/release-local-verify.md](evidence/release-local-verify.md).

## Pre-flight (T-24h and T-1h)

- [ ] Confirm panel-accessible device reaches `http://localhost:5173`,
      `http://localhost:8000/docs`, `http://localhost:3000` (or VM URL once
      deployed — **VM deploy still pending**).
- [ ] Stack running: `DATA_SEED=7 DATA_CLAIMS=80 docker compose --profile
      dispatch --profile observability up -d` (env overrides required while the
      volume holds the seed-7 dataset; see evidence note). For the documented
      seed-42 fixtures, reset volumes first — destructive, do deliberately.
- [ ] Sign in as bootstrap `admin` / `.env` `AUTH_BOOTSTRAP_PASSWORD`
      (JWT TTL 300 s — re-login if expired mid-demo).
- [ ] **Open item:** bootstrap admin only sees `CLM-20260004`. For the
      controlled-failure step, create or scope a reviewer to a NEEDS_INFO or
      REFER_SIU claim in the queue before rehearsal (Admin console → Users),
      or accept showing the stale-approval rejection as the failure beat.
- [ ] Recording fallback captured from the same commit (path to be linked in
      demo.md once recorded).
- [ ] Deck open: `slides.pptx` (generated from slides.md); backup slides ready
      for Q&A.

## Speakers and timeboxes (from demo.md)

| Time | Speaker | Segment | Handoff cue |
| --- | --- | --- | --- |
| 0:00–2:00 | Ahmed Jamal | Problem, outcome, success criteria | → "Who pays for that today?" hand to Praveen |
| 2:00–5:00 | Praveen Potdar | Architecture, deterministic-rules trade-off | → "Let me show it live." hand to Tamil |
| 5:00–11:00 | Tamil Selvam | Live demo: queue → triage → SSE → evidence → approve | Operator: screen-share operator (Jamal) drives; Tamil narrates |
| 11:00–15:00 | Soundararajan Mani | Approval boundary + controlled failure + eval | → "Now the safety and ops story." hand to Mahesh |
| 15:00–18:00 | Mahesh | PII guards, Langfuse, Compose ops; Swagat Q&A support | → "Where does this stand?" hand to Jamal |
| 18:00–20:00 | Ahmed Jamal | Limitations and close | → Q&A |

## Demo steps — operator, action, expected, fallback

| Step | Operator | Action | Expected | Fallback |
| --- | --- | --- | --- | --- |
| 1. Queue | Tamil | Open `localhost:5173`, sign in, open claims queue | Claim list; select `CLM-20260004` (only claim in bootstrap scope) | Screenshot/recording of queue |
| 2. Triage | Tamil | Start triage; watch SSE status events | Live node events → `decision` event: COVERED, cited clauses, payout ₹128,000, `awaiting_approval` (~3.5 s graph latency locally) | Recording of same flow; snapshot-fallback banner is itself demoable |
| 3. Evidence | Tamil | Expand citations / payout breakdown | Clause texts with policy versions and content hashes | `/docs` API or pre-open result view |
| 4. Approve | Soundararajan Mani | Approve the COVERED proposal (claim v1 / proposal v1) | SSE `recorded`, action_id, audit + outbox receipt | API docs if UI slow |
| 5. Stale/unauthorized rejection | Soundararajan Mani | Re-submit approval with wrong `expected_proposal_version` (e.g. 99) via `/docs` or UI | HTTP 409 `review the current proposal`, no write | Approval tests in `tests/` |
| 6. Controlled failure | Ahmed Jamal | Reject or edit-with-note a second proposal; show NEEDS_INFO/SIU claim | Rejection/edit → no unauthorized write; audit shows reviewer, versions, note | Pre-seeded NEEDS_INFO/SIU claim — **needs reviewer scoping (see pre-flight)** |
| 7. Payout (optional) | Mahesh | `GET /claims/CLM-20260004/payouts/{action_id}`; dispatcher already running under dispatch profile | `delivery_state: SUCCEEDED`, receipt `simulated:…` | Show PENDING→SUCCEEDED transition recorded in evidence note |
| 8. Traces | Mahesh | Open Langfuse `localhost:3000`, project ClaimSense-Triage | `claimsense-triage` trace with `llm.provider.complete` GENERATION (gpt-4o-mini, ~5.4k tokens, ~$0.0008); payout trace `payout.redis.*` spans | Evidence note ClickHouse query output; offline mode shows no generation by design |

Verified timings from dry run (2026-12-22, seed-7 dataset): see
`evidence/release-local-verify.md` — triage decision 3508 ms, approval 172 ms,
payout SUCCEEDED within ~10 s of dispatcher start.

## Feedback capture

| # | Speaker / area | Feedback | Severity (blocker / fix / nit) | Disposition | Recheck |
| --- | --- | --- | --- | --- | --- |
| 1 | | | | | |
| 2 | | | | | |
| 3 | | | | | |

## Dry-run results (agent dry run, 2026-12-22, commit `1af256e`)

- Stack bring-up: PASS after seed-override workaround; see evidence note for the
  `DatasetConflictError` env issue and the minio first-start flake.
- Health/frontend/Langfuse endpoints: all PASS.
- Full API journey incl. live model, approval, stale rejection, payout:
  PASS — details and IDs in `evidence/release-local-verify.md`.
- Live Langfuse traces: VERIFIED (trace IDs recorded in evidence note).
- UI click-through (React screens, SSE rendering in browser): NOT performed —
  API-level dry run only; human rehearsal still required.
- Failure-demo claim visibility: UNVERIFIED — bootstrap admin scope shows only
  `CLM-20260004`; NEEDS_INFO/SIU demo needs a scoped reviewer.

## Sign-off

- Actual timing and feedback: **pending human rehearsal**
- Fix or disposition and recheck: pending
- Jamal's readiness decision: **pending** — do not present as approved
