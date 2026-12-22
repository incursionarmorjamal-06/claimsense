# Approved calibration addendum: Pydantic contracts

- **Status:** Approved
- **Approval evidence:** Jamal approved the focused Pydantic-contract calibration on 2026-12-22.
- **Baseline:** The approved project calibration is recorded in [`templates/calibration.md`](templates/calibration.md); the approved BRD is in [`templates/brief.md`](templates/brief.md). This addendum is limited to the Pydantic contract question and does not replace either document.
- **Source limitation:** The original organizer brief and scorecard files were not present in the checkout during this review. The approved BRD, calibration, TDDs, and current project state are used as available authority.
- **Current project state:** The worktree contains substantial uncommitted changes. This addendum records guidance only; it does not imply those changes have been reviewed or approved.

## Decision

Keep the approved scope and architecture unchanged. Use Pydantic v2 as the source of truth for the structured model-assessment contract and validation. Derive or adapt the provider JSON Schema from that contract, and verify the actual provider-facing schema against the supported strict-JSON-schema subset. Retain contextual domain checks outside the schema, including whether cited clause IDs were supplied to the model.

Apply `extra="forbid"` at untrusted model and request boundaries where compatibility checks support it. Use strict validation selectively for boundary fields; do not enable strictness globally without checking existing producer/consumer examples. Improve broad nested DTO types where the agreed contracts provide enough structure. Reconcile duplicate `CommitReceipt` definitions through one shared boundary contract or an explicit, tested conversion. Internal dataclasses, `TypedDict`s, and protocols remain appropriate where they model internal state or behavior; do not replace them solely for uniformity.

This decision does not change BRD metrics, scoring targets, model-provider choice, approval policy, runtime architecture, or the approved TDD ownership boundaries. It does not authorize implementation in the current dirty worktree. Changes to an approved TDD or shared API contract require their owners' review and the applicable Jamal approval before implementation.

## Specialist guidance

| Group | Applicable requirements | Inputs | Output evidence | Checks | Dependencies and gaps |
| --- | --- | --- | --- | --- | --- |
| Product and requirements | BRD §5 typed contracts and the unchanged user journey and success measures | Approved BRD and baseline calibration; current API, MCP, SSE, and model examples | Contract changes mapped to the existing requirements; no new product scope or scorecard claim | Confirm the assessment result, API responses, approval requests, MCP receipts, and SSE payloads preserve their agreed shapes | Original organizer source files are unavailable in this checkout; escalate only if an actual source conflicts with the approved BRD |
| Architecture and design | Typed contract boundaries; strict structured model output; safe validation before proposal or writes | Approved architecture; TDD 01B, 03B, 03C, 04; producer/consumer examples | Reviewed schema and ownership note describing provider, API, MCP, and internal boundaries | Keep schema validation distinct from business-rule, citation-scope, PII, approval, and persistence checks; do not introduce a second incompatible wire contract | B owns model-adapter changes; E owns shared API contracts; C/D coordinate approval and MCP receipt contracts. Any TDD or frozen-contract change needs owner review and approval |
| Implementation | Pydantic v2 parsing/serialization at selected boundaries; backward-compatible contract changes | Approved contract examples and schema; existing `backend/app/contracts.py`, model adapter, MCP outputs, and approval receipt types | Typed assessment contract; provider schema adapter if needed; explicit serialized receipt mapping; focused tests | Test valid/invalid assessment data, unexpected fields, boundary coercion, provider schema compatibility, allowed citation IDs, OpenAPI/SSE parity, and MCP receipt serialization | Do not modify the uncommitted implementation until the relevant owner reviews the exact diff and its TDD/contract change is approved |
| Evaluation and safety | Malformed or unexpected model output fails safely; no weakening of citation, PII, injection, approval, or no-write requirements | Existing mocked provider tests, adversarial cases, red-team fixtures, and shared contract examples | Test results showing invalid output is rejected and safe failure remains intact | Include unknown fields, wrong types, duplicates, unknown citations, malformed nested exclusion evidence, PII canaries, and unchanged approval/write assertions | Evaluation must remain side-effect-free; preserve existing safety criteria and do not claim new quality gains from schema validation alone |
| Delivery and presentation | Reproducible Pydantic v2 runtime and explainable contract evidence | Existing Python dependency manifests/lockfile, OpenAPI output, CI, and clean-clone procedure | Dependency/import check, generated API contract evidence, and a concise explanation of model-output validation | Verify the locked environment and API/MCP serialization after approved code changes; report only checks actually run | Existing dependency edits are uncommitted. No new dependency or release scope is approved by this addendum |

## Acceptance evidence before implementation is considered complete

1. The structured assessment contract and provider-facing strict JSON Schema agree for required fields, enums, nested evidence, and forbidden additional properties.
2. Provider and offline assessment paths pass through equivalent structural validation while preserving the existing serialized assessment shape.
3. Context-dependent validation remains explicit and tested, especially supplied-clause membership; Pydantic parsing alone is not treated as authorization or business-rule validation.
4. Public request/response, SSE, and MCP payload shapes remain compatible with the approved examples, or a separately approved contract revision records the change.
5. The approval receipt has one documented wire shape and a tested conversion or shared boundary type, without conflating the internal domain representation with transport serialization.
6. Focused tests cover malformed data, extra fields, invalid types, nested evidence, citation scope, and safe failure. Relevant full checks and their actual results are recorded before release claims.

## Approval boundary

This addendum approves the direction for future contract work, not a particular code diff, TDD amendment, PR, or release. Review and approve those at their normal checkpoints before implementation or merge.
