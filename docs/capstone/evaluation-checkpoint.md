# Milestone 4 · Evaluation and safety

**In progress · 2026-12-22.** Jamal authorized advancing from the Vertical Slice. [Milestone 3 record](vertical-slice.md) · [Paired assessment report](../eval_report.md)

## Evaluation isolation

The evaluation process mounts only authentication and the assessment route. Its startup uses the pre-provisioned data and reviewer registry without migrating, seeding reviewers, opening a persistent checkpoint saver, or constructing the interactive graph. The isolation regression test verifies that triage start, approval, cancellation and admin writes are unavailable in the evaluation process.

The assessment graph uses scoped MCP read calls and ephemeral state. TDD 10 permits the API to update `api_claim_versions` so the public claim revision remains an integer. That table is version-mapping metadata. The Milestone 3 database comparison omitted it and establishes unchanged state only for inspected business tables. The Milestone 4 checks include it separately. [Approved evaluation-profile contract](tdd/10-app-owned-auth-contracts.md#evaluation-profile-boundary)

Both PostgreSQL evaluator roles had table write privileges only on `api_claim_versions`. The actual restricted seed-42 API scored the synthetic claim and returned HTTP 404 for interactive triage, approval, cancellation and admin writes.

The full Python suite passed **169 tests** and skipped **38**. The observability, prompt and guard subset passed **36 tests**. Ruff, mypy and the offline lock check passed, and both optional Compose profiles validated.

## Evidence and decisions

- The earlier candidate matched all decisions and primary clauses on 22 paired cases and 21 unseen cases. Its scoped citation checks passed all 43 cases at USD 0 model cost per case. [Per-case results](evidence/vertical-slice-assessments.json)
- The synthetic streamed run flagged the instruction and PII, preserved the expected recommendation, paused for approval, and produced no action. The synthetic raw statement, embedded instruction, email and phone were absent from its SSE response. [SSE canary check](evidence/evaluation-sse-privacy.json)
- The live provider remains outside this offline evaluation. Provider billing, live input-canary absence, and a production release candidate require their respective verification.
