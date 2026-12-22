# ClaimSense panel slides — draft outline

Candidate: `1af256e` on `work/observability-tracing`. 20 min + 15 min Q&A.
Speaker order matches [demo.md](demo.md). **Rehearsal pending — Jamal's
readiness decision required before presenting.**

Editable deck generated from this outline: [slides.pptx](slides.pptx)
(8 slides, widescreen, speaker notes with evidence links; verified by
re-opening with python-pptx on 2026-12-22). Rehearsal run of show:
[rehearsal-checklist.md](rehearsal-checklist.md).

## Slide 1 — Problem (Jamal, 0:00–2:00)
- Claims handlers reconcile statements, policy periods, documents, fraud
  signals and payouts manually — repetitive, time-sensitive, consequential.
- Goal: consistent, cited triage recommendations with the licensed human
  accountable for the final decision. Not automation — decision support.

## Slide 2 — Architecture (Praveen, 2:00–5:00)
- React → FastAPI → LangGraph workflow → guards → optional bounded model.
- Deterministic rules own decisions and payouts; the model produces structured
  assessment only, with no write authority.
- Key trade-off: BM25 file-backed retrieval now vs pgvector target;
  PostgreSQL system of record with outbox + scoped MCP tools.
- Diagram: `docs/agent-design.mmd` / `docs/system-design.mmd`.

## Slide 3 — Live demo (Tamil, 5:00–11:00)
- Journey: sign in → claims queue → select claim → start triage → live SSE
  workflow events → evidence, citations, payout → approve / edit / reject.
- Show one approved decision live; recording fallback if SSE stalls
  (snapshot fallback is itself a feature).

## Slide 4 — Approval boundary + eval (Mani, 11:00–15:00)
- Approval bound to claim + proposal + action versions + reviewer;
  stale/unauthorized approvals rejected with no write; edit creates a new
  version; override notes required.
- Evaluation: 22-case golden set, offline baseline metrics at 1.0, p50/p95
  latency; honest caveat — ground truth shares the fixture pipeline.
- Evidence: `eval/reports/baseline_offline.json`, approval tests.

## Slide 5 — Safety, cost, ops (Mahesh, 15:00–18:00)
- PII screening and prompt-injection guardrails; typed contract validation;
  allowlisted Langfuse tracing; separate MCP bearer scopes per tool.
- Ops: Docker Compose profiles, migrations, outbox dispatcher, rollback in
  `docs/ops.md`. Swagat: acknowledge contribution / Q&A support.

## Slide 6 — Limitations & close (Jamal, 18:00–20:00)
- BM25 vs pgvector target; simulated payout delivery; disposable-DB-only
  integration evidence; Compose smoke and live-model runs verified locally
  2026-12-22 @ `1af256e` (unseen-seed and VM deployment still pending);
  safety/release checkpoint items still open in `docs/redteam.md`.
- Close: what was verified, what was disclosed, where the evidence lives.

## Backup slides (Q&A)
- Red-team findings and dispositions (`docs/redteam.md`)
- Unseen-seed evaluation protocol (`docs/eval_report.md`)
- Architecture findings (`docs/architecture-review.md`)
