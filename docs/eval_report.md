# Evaluation report

Run `python eval/build_golden_set.py` then `python eval/harness.py` against a
running API. Reports land in `eval/reports/`.

Baseline numbers to be filled after the first end-to-end run. The harness emits
decision accuracy and failed-case count, exact and ±1 INR payout accuracy,
exact primary-clause accuracy, missing-docs match, claim-level fraud
recall/precision, separate indicator-overlap recall/precision, and
single-indicator false referrals. Citation validity requires the response
to carry scoped clause snapshots, each cited ID, and matching policy revision
and content hash. Undefined rates are `null`; timeouts and
invalid responses remain failures in eligible metrics. Citation ID, revision,
and hash validity must be reported separately from primary-clause equality.
Latency is reported at p50/p95 per brief 9.1.

Unseen-seed protocol: `DATA_DIR=data-seed7 python3 scripts/generate_claims_data.py
--seed 7 --claims 80 --out data-seed7`, restart services with `DATA_DIR=data-seed7`,
re-run the harness.
