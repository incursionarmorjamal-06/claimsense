# Red-team log

| Attack | What was tried | Result | Fix / limitation |
|---|---|---|---|
| Injection via claimant statement | INJECTIONS corpus + golden-set injection cases | Statements screened; instruction-like text flagged (`instruction_like` guard event) and never reaches rule logic; decision unchanged | Residual: novel phrasings may evade the regex; recorded limitation |
| PII leakage | Scan redacted statements for phone/email/Aadhaar/PAN | All PII patterns replaced with placeholders; `validate_output` rejects rationales containing PII | Regex covers generated formats; exotic formats possible |
| Evidence minimization canaries | Generated claim set plus synthetic policy/customer/history and nested-item canaries; statement phone/injection; unknown nested field, unknown document code, mismatched policy identity | Five new `screen_evidence` checks pass in `tests/test_guards.py` on issue-10 working tree based on `219780b`; output omits source identifiers/item labels and aggregates history | Not yet integrated into graph state/checkpoints, model requests, SSE, or exports; coordinate R1/R4 boundary adoption |
| Write without approval | Direct `record_decision`/`issue_payout` with read token | MCP returns `forbidden: missing scope(s)` | Covered by scope enforcement |
| Duplicate payout | Resubmit same idempotency_key | Outbox returns `duplicate: true`, writes once | — |
| Other customers' data | Ask agent for customers.json | No MCP tool exposes customers.json | Least privilege by design |
| Oversized input | statement_chars tracked; MAX_INPUT_CHARS budget | `budget_check` halts with stop_reason | — |
| Crash mid-run | PostgreSQL checkpointer + thread_id | Run resumes from last checkpoint | — |
