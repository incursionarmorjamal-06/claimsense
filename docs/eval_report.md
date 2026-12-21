# Evaluation report

Run `python eval/build_golden_set.py` then `python eval/harness.py` against a
running API. Reports land in `eval/reports/`.

Baseline numbers to be filled after the first end-to-end run; the harness emits
decision accuracy, payout accuracy, primary-clause citation, missing-docs match,
fraud recall/precision and p50/p95 latency per brief 9.1.

Unseen-seed protocol: `DATA_DIR=data-seed7 python3 scripts/generate_claims_data.py
--seed 7 --claims 80 --out data-seed7`, restart services with `DATA_DIR=data-seed7`,
re-run the harness.
