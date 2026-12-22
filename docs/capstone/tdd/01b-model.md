# TDD 01B — Model adapter and cost controls

**Approved by Jamal · R1 · Seat B · [Issue #2](https://github.com/incursionarmorjamal-06/claimsense/issues/2) · Named owner pending.** [Ownership and contracts](README.md)

Expose `assess(screened_input, ranked_hits, budget) → assessment, usage`. Use an offline deterministic provider without a key and an optional OpenAI-compatible gpt-4o-mini provider. Keep the prompt ID, template revision, model, price table revision and corpus revision with each run. Delimit untrusted text, allow only supplied clause references and validate structured output against a strict schema for exclusion evidence and rationale. R1 retains decision and settlement authority.

Keep system and user prompt wording in Jinja templates under `backend/app/agent/prompts/`; render claim and evidence values as data, never as template source.

Bound context, completion tokens, request duration and run cost before calling. Reserve worst-case spend using configured prices. Permit at most one live call per normal assessment and disable implicit retries. Persist the attempt marker through 03 before sending. After an ambiguous response stop with unknown usage and prevent automatic resubmission. Use asynchronous I/O and propagate cancellation. Approval resume consumes the saved proposal.

Report prompt and completion tokens, total tokens, cost_usd, elapsed milliseconds and usage_status. Set offline usage to zero, measured usage to provider counts with price-derived cost, and unknown fields to null. Missing prices leave cost unknown. Never log request bodies. R6 screens results before publication.

Use mocked provider transport for offline, success, timeout, missing usage, malformed JSON, spoofed roles and budget exhaustion. Assert call counts, cost arithmetic, no network offline, no resume charge and equal usage in JSON and streamed results.
