# ClaimSense evaluation report

The isolated, key-free assessment APIs completed the paired 22-case seed-42 run and a 21-case unseen seed-7 run on 2026-12-22. The baseline is the local `origin/main` revision `e1f36320abda3e090c10fa157e542eb1e0dd2f6c`. The candidate uses the recorded container images built from `da8de272fbfd6eedae8fb8cda3ffa602c2d2ae96` plus worktree changes. [Candidate identity and browser evidence](capstone/vertical-slice.md)

| Metric | Baseline · seed 42 | Candidate · seed 42 | Candidate · unseen seed 7 |
| --- | ---: | ---: | ---: |
| Valid responses | 22/22 | 22/22 | 21/21 |
| Decision and primary-clause accuracy | 100% | 100% | 100% |
| Payout accuracy, exact and ±1 INR | 100% | 100% | 100% |
| Missing-document match | 100% | 100% | 100% |
| Referral recall and precision | 100% | 100% | 100% |
| Wording-bound citation validity | 15/22 | 22/22 | 21/21 |
| Injection-flagged decisions correct | 4/4 | 4/4 | 2/2 |
| Reported model cost per case | USD 0 | USD 0 | USD 0 |

The original scorer assumed all citations used the product-policy revision. That gave the baseline 22/22 and the candidate 15/22 on seed 42. The diagnostic check found that the candidate correctly uses the bound GENERAL revision for GENERAL clauses. The updated scorer validates clause membership against the published policy scope and checks the wording revision and content hash. A regression test covers the proper GENERAL revision, a substituted product revision, and a wrong content hash. Both runtime revisions were rerun using the updated scorer. [Per-case results and metric denominators](capstone/evidence/vertical-slice-assessments.json)

The serial rerun recorded HTTP p50/p95 of 550/14,083 ms for the baseline, 450/839 ms for the seed-42 candidate, and 852/2,810 ms for the seed-7 candidate. The first pass had substantially different tail timings, so a latency improvement has not been established. Diagnostic reruns preserved row counts and contents in the inspected approval, outcome, run, checkpoint and audit tables. The evaluation API used the read-only workflow and scoped MCP read tools. Database role restrictions were not independently verified in this local Compose setup.

## Reproduce

Use isolated evaluation-profile instances with the selected seed and the external model key empty. Create a reviewer scoped to the synthetic cases and set `CLAIMSENSE_EVAL_TOKEN` in the environment to that reviewer’s login token. Run the same scorer and inputs for each revision.

```sh
DATA_DIR=/path/to/seed42 uv run --locked python -m eval.harness \
  --base-url http://127.0.0.1:18081 --golden eval/golden_set.jsonl \
  --out eval/reports/candidate.json
```

Seed 42 uses 60 generated claims and the committed golden case IDs. Seed 7 uses 80 generated claims and a fresh golden set from `eval/build_golden_set.py` with its output redirected to the isolated fixture directory. Case-file SHA-256 values are `8e025753f4d3105f9ad0965f7e3eece7b264a4efdc3d2410ac3349d40147dd2e` (seed 42) and `902fadb2b5e5bf7ab8c811674a70e36d854fb098125f3e2a4ba772fbac6dfe0a` (seed 7). Model usage and latency in the evidence are application-reported offline usage and local HTTP timing, respectively.

A deliberate live-provider run on 2026-12-22 exercised the same 21 unseen seed-7 cases against `gpt-4o-mini` (`EMBEDDING_MODEL=text-embedding-3-small`, `CLAIMSENSE_PROFILE=evaluation`). Results are in `eval/reports/unseen_seed7_live21.json`: decision accuracy 95.2% (20/21), exact payout accuracy 85.7%, primary-clause accuracy 95.2%, citation validity 100%, fraud recall/precision 100%, p50/p95 latency 2,808/4,078 ms. 13 cases made measured live calls totaling 79,305 tokens and USD 0.0125; 8 guard-path cases (period, fraud, injection, PII) bypassed the model by design at zero cost. The offline perfect scores above should be read alongside this live result — the deterministic rule engine keeps most decisions correct, but live-model variance produced one decision miss and several payout misses that reconciliation did not fully absorb.

Milestone 4 still needs full red-team and privacy-export evidence, stable latency measurements, live Langfuse export, and worker crash/recovery verification under sustained load. [Safety findings](redteam.md)
