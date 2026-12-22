# Milestone 3 · Vertical Slice

**Ready for Jamal’s review · 2026-12-22.** The browser-to-agent flow and golden-set baseline are recorded. Milestone 4 evaluation is underway. [Review checklist](templates/checkpoint.md) · [Evaluation report](../eval_report.md)

The candidate came from `work/observability-tracing` at `da8de272fbfd6eedae8fb8cda3ffa602c2d2ae96` with local edits present at image build time. The running images identify the tested candidate:

| Service | Image ID |
| --- | --- |
| Frontend | `sha256:2a7aa9316b1411d7c5705e05ae0c1ec4f6f77bae1c89f3f0a85eab392a0ec9eb` |
| Backend and agent worker | `sha256:18cf83a559c54243bf6c86785a042a2877f0c2c98285df125308465a284a0ff0` |
| Claims MCP | `sha256:cac8fbe9448912e81e509edbdd3a9759d35ed80a3ba37015fb99440e36349d9a` |

## Observed run

- Chrome signed in with a dedicated synthetic reviewer, selected `CLM-20260013`, and started triage through the React workbench. The queued worker streamed progress, retrieval evidence, and instruction-like, email and phone guard signals.
- Run `f83101f0320b4f96` recommended `COVERED` with primary citation `TRAVEL-2.1` and an INR 107,000 simulated payout. The proposal reached the approval gate with both claim and proposal versions and no recorded action. Recommendation latency was 1,153 ms.
- A wrong password and an unauthenticated approval attempt both returned HTTP 401. The authenticated reviewer approved in the browser. The stream ended with a recorded action and pending simulated payout. Repeating the approval returned the same action ID.
- The streamed run and each candidate assessment reported offline mode, zero tokens and USD 0 model cost. The 22-case seed-42 set includes four injection-flagged and nine PII-flagged cases. All 22 decisions and primary clauses matched their expected labels. [Browser event record](evidence/vertical-slice-browser.json) · [Per-case assessment results](evidence/vertical-slice-assessments.json)
- The backend suite passed 168 tests and skipped 38. Frontend type checking passed, and the authenticated evaluation CLI returned 22 valid results with 100% citation validity.

## Gaps and handoff

- Seat F and Seat B review the citation scorer fix and comparative results. The legacy scorer used the product revision for GENERAL citations. The corrected scorer verifies each clause’s applicable wording revision and content hash.
- Seat E checks the cancellation test on the frozen candidate. The initial full frontend run failed one cancellation test and the rerun passed all 26 tests.
- PostgreSQL contained one outcome, one consumed approval and one due outbox row. The original dispatcher image failed to import `langgraph` and restarted before claiming the row. The checkout already declared the missing dependency, but a clean rebuild timed out downloading a wheel. A diagnostic image using the locked packages from the tested backend image recovered the same action, recorded one successful delivery in one attempt, and persisted a receipt. The standard dispatcher build still needs verification on the frozen candidate.
- Seats D and F still need a repeatable latency check, allowlisted Langfuse export and leakage evidence, and a deliberate live-model run if live-provider cost and usage are required. The offline run verifies model cost only. The complete Milestone 4 review remains pending.
