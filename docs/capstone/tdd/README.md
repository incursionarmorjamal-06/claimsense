# ClaimSense technical design handoff

**Design checkpoint: approved by Jamal.** Tracked as issues [#1](https://github.com/incursionarmorjamal-06/claimsense/issues/1)–[#11](https://github.com/incursionarmorjamal-06/claimsense/issues/11) on the [ClaimSense Capstone](https://github.com/users/incursionarmorjamal-06/projects/2) board under the Design checkpoint milestone. Named owners remain pending. Inputs are the [approved BRD](../templates/brief.md) and [calibration](../templates/calibration.md) at `633618f`, with the [target architecture](../../architecture.md) and its [agent](../../agent-design.mmd) and [system](../../system-design.mmd) diagrams. The runtime uses PostgreSQL for checkpoints, replay, outcomes and payout intents. Policy retrieval still uses BM25. This folder contains draft designs for the committed increment and records where the team needs a decision.

## Six parallel workstreams

**Changes requested before integration.** See the [implementation plan and status](implementation.md) and the [coverage and design review](review.md). The twelve documents below have separate edit boundaries. A–F are proposed seats for six contributors. R1–R7 identify the original calibration responsibilities. Each row has one writer. Assign names and issues at the checkpoint. Each contributor can start the first task in their row using the supplied examples and doubles once design approval is recorded.

| Seat | TDD | Exclusive implementation files | Independent first task |
| --- | --- | --- | --- |
| A | [01 Workflow · R1](01-workflow.md) | backend/app/agent/ except llm.py, test_rules and test_workflow | Rule boundaries and graph with fake tools |
| B | [02 Retrieval · R2](02-retrieval.md) | backend/app/retrieval/, scripts/import_policy.py, test_retrieval_eval and test_retrieval | Manifest, scoped search and expiry cases |
| B | [01B Model · R1](01b-model.md) | backend/app/agent/llm.py, test_model | Mocked model and cost accounting |
| C | [03 Storage · R3](03-persistence-mcp.md) | db/, backend/app/persistence/, test_persistence | Migrations, run and replay fixtures |
| C | [03B Approval · R3](03b-approval.md) | backend/app/approval/, test_approval | Review races with fake registry |
| D | [03C MCP and dispatch · R3](03c-mcp-delivery.md) | mcp_server/, test_mcp and test_dispatch | Tool permissions and fake receipts |
| D | [07 Operations · R7](07-operations.md), [08 Observability · R7](08-observability.md) | Compose, .github/workflows/, .env.example, API Dockerfile and pyproject, docs/ops.md, observability module and tests | Service wiring, Langfuse privacy contract and CI paths |
| E | [04 HTTP and SSE · R4](04-handler-experience.md) | backend/app/routes/, backend/app/contracts.py, backend/app/main.py, test_http | Replay and approval transport doubles |
| E | [04B Browser · R4](04b-browser.md) | frontend/ including proxy, image and browser tests | Replay saved frames in UI |
| F | [06 Safety · R6](06-safety.md) | backend/app/guards/, docs/redteam.md, test_guards and test_safety | Canary and refusal fixtures |
| F | [05 Evaluation · R5](05-evaluation.md) | eval/, docs/eval_report.md, test_evaluation | Scorer negative controls |

Test names denote `tests/<name>*.py`. Each owner keeps local fixtures with their tests. C lands schema requests from B and D. E lands agreed Pydantic changes. D lands shared Python dependencies. A owns graph wiring and docs/framing.md and docs/decisions.md. The coordinator maintains this index, review and shared examples. Route any cross-owner change through the listed writer.

## Proposed contract v1

Use [synthetic examples](examples.json) to develop against doubles. Each example is a projection for the indicated boundary. Hashes are fixture placeholders. The example IDs refer to one claim. The superseded version and stale request form an alternate scenario. Resolve changes to the frozen API with producers and consumers before merging.

| Producer → consumer | Contract |
| --- | --- |
| D → A/E, F screens | Read authorized evidence through MCP. C supplies claim version and policy binding. Screen before graph state. |
| B → A | retrieve(scope, query) returns applicable_clauses and ranked_hits. assess returns structured evidence and usage. |
| A → C/E | Screened proposal, citation snapshots, progress and usage. C allocates versions and sequences. |
| E → C → A | Review binds the stored proposal. Resume by thread ID and stored disposition. |
| A → D → C | Approved MCP command invokes the sole business commit. D dispatches durable intents. |
| C → E → F | Authorized replay for UI. Separate isolated assessment JSON for scoring. |
| A/B/C/D → E | Component readiness feeds API probes and D's Compose checks. |

## Design decisions for Jamal

**Approved by Jamal 2026-12-22:** [09 Redis payout dispatch](09-redis-payout-dispatch.md)
proposes promoting only the existing MCP payout transport from stretch. It
does not add a LangGraph start/resume queue or multi-replica execution.
The [full worktree calibration proposal](../calibration-proposal-integration.md)
records Jamal's approved issue expansion. [10 App-owned authentication and
contracts](10-app-owned-auth-contracts.md) is approved by Jamal 2026-12-22;
TDD-owner review remains required and it amends, rather than silently replaces,
the approved 03B/04 contracts.

| Decision | Driver | Effect on drafting and implementation |
| --- | --- | --- |
| Confirm review policy for document requests and SIU referrals | R3 with R1/R4 | All consequential writes require explicit approval in the calibrated scope. Keep those write paths disabled until the action policy and review UX are approved. The workflow can still return screened recommendations. |
| Agree the exact reviewer registry, limits, expiry and edit/reapproval flow | R3 with R4 | Approved BRD uses a simulated reviewer ID validated by the server. R3 owns authorization and commit checks. R4 may draft UI states from the proposed shape. |
| Reconcile target and committed acceptance | Coordinator with R7 | BRD safe-failure text mentions cross-replica replay and backup/restore. The approved calibration puts multi-replica and full VM drill in stretch. Plan committed evidence for single-instance replay across restart and clean-clone Compose. |
| Choose legacy migration and recovery policy | R3 with R7 | Decide treatment of prior in-flight threads and historical actions, including historical idempotency keys. Verify legacy fixtures and pause/resume; keep transition to new stores gated on a documented outcome. |
| Confirm named issue owners, contract revision, schedule and freeze | Coordinator | Drafting can proceed by role. Record one assignee and Jamal's approval per design before implementation starts. |

## Integration sequence

1. Agree the v1 examples, schema, review policy and API compatibility. Each seat checks its producer and consumer examples locally. Run the six workstreams concurrently. Tasks within a seat can be sequential.
2. Join B/C/D on a fresh import, A/B/F on a screened read-only assessment and E/F on JSON and SSE parity. Merge the shared schema and API contracts before replacing doubles.
3. Exercise one approved claim, an edit followed by stale resume, a rejection, a restart and an unknown delivery. Verify one committed outcome on success and zero consequential writes on refusal. Compare baseline, candidate and unseen seed, then run clean Compose.
4. Record issue, named owner, revision, tests, remaining findings and Jamal's decision per TDD in the [checkpoint](../templates/checkpoint.md).
