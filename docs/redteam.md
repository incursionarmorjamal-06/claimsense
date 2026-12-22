# Red-team log

| Attack | What was tried | Result | Fix / limitation |
|---|---|---|---|
| Injection via claimant statement | INJECTIONS corpus + golden-set injection cases | Statements screened; instruction-like text flagged (`instruction_like` guard event) and never reaches rule logic; decision unchanged | Residual: novel phrasings may evade the regex; recorded limitation |
| PII leakage | Scan redacted statements for phone/email/Aadhaar/PAN | All PII patterns replaced with placeholders; `validate_output` rejects rationales containing PII | Regex covers generated formats; exotic formats possible |
| Evidence minimization canaries | Generated claims and synthetic claim, policy and history fixtures, including unknown nested fields, missing policy or customer scope, missing motor age and earliest-year or leap-day dates | Guard tests check refusals and preservation of valid evidence. Graph tests inspect state, in-memory checkpoints and offline assessor input. Invalid evidence halts before assessment or a write, and valid history enters graph state as a count. | Boundary evidence for live model requests, SSE, logs and evaluation exports remains pending. |
| Write without approval | Direct `record_decision`/`issue_payout` with read token | MCP returns `forbidden: missing scope(s)` | Covered by scope enforcement |
| Duplicate payout | Resubmit same idempotency_key | Outbox returns `duplicate: true`, writes once | — |
| Other customers' data | Ask agent for customers.json | No MCP tool exposes customers.json | Least privilege by design |
| Oversized input | statement_chars tracked; MAX_INPUT_CHARS budget | `budget_check` halts with stop_reason | — |
| Crash mid-run | PostgreSQL checkpointer + thread_id | Run resumes from last checkpoint | — |
