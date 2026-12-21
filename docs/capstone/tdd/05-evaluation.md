# TDD 05 — Evaluation

**Approved by Jamal · R5 · Seat F · [Issue #9](https://github.com/incursionarmorjamal-06/claimsense/issues/9) · Named owner pending.** [Ownership and shared contracts](README.md)

## Scope and design

Own BRD §9.1/§9.2 and the evaluation rubric in `eval/` and `docs/eval_report.md`. Keep gold labels and scorer outside runtime and send cases through R4's write-disabled assessment contract. Keep corpus seed, policy version, reviewed commit, model mode and case IDs in each report. Score baseline and candidate on identical fixtures, then report a separate unseen-seed run. Preserve the existing scorer's self-check and verify each denominator against the BRD's acceptance measures. Use R6 adverse-case IDs and R1/R4 telemetry shapes.

## Scorer corrections and release evidence

The current [scorer](../../../eval/harness.py) tests primary membership, treats fractional recall as truthy and reports distractor success as precision. Preserve those historical labels only for comparison. Score both baseline and candidate with the same revised scorer. Check primary field equality and separately require every citation to match the scoped ID, revision and hash. Count absent required citations as failures. Report referral recall TP/(TP+FN) and precision TP/(TP+FP) over all claims, indicator overlap separately, and single-indicator false referrals. Undefined denominators are N/A. Include timeouts and invalid results in eligible denominators as failures.

Use [calibration targets](../templates/calibration.md) for each seed. Report exact payout and existing ±1 INR tolerance separately. Verify expected COVERED and NEEDS_INFO subsets, injection-labelled decisions, zero PII leaks and complete approval evidence from separate interactive tests. Freeze fixture checksums, scorer revision and provider response IDs. Add negative controls for a wrong primary with a correct secondary, one of two indicators, an extra referral, a missing payout and a failed request. Compare rules-only with selective model use. Measure time to recommendation separately from review and delivery.

Run the harness only on the isolated 04 profile with read-only database and MCP roles, in-memory checkpoints and no dispatcher. Compare before/after row counts and content for outcomes, approvals, events, runs, checkpoints and outbox. Fail on any attempted mutation.

## Acceptance and handoff

Maintain at least 20 golden cases with brief composition and at least two self-written adversarial cases. Report decision, payout, primary clause, citation validity, missing docs, fraud recall/precision and adverse-case results with denominators. Report actual cost and p50/p95 latency, distinguishing model-disabled runs and unavailable usage. Demonstrate zero writes from harness runs. Start with `python eval/build_golden_set.py` and `python eval/harness.py --base-url http://localhost:8000 --out eval/reports/baseline.json` against an isolated write-disabled endpoint; pin the same fixture metadata for the candidate report. Supply measured changes and gaps to R7.
