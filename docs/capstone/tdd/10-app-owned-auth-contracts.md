# Draft TDD 10 — App-owned reviewer authentication and API contracts

**Status:** Approved by Jamal on 2026-12-22 under issue #24.
**Proposed owners:** R3 (reviewer registry/authorization), R4 (HTTP and UI),
R7 (runtime secrets and packaging).

## Requirement and scope

The current approved BRD/calibration uses simulated reviewer identity supplied
to the server and defers production identity. The current uncommitted worktree
adds password login, HS256 JWTs, a PostgreSQL reviewer registry and a React
sign-in flow. This design proposes an app-owned identity path for the capstone
demo only; it does not claim OIDC/SSO, production identity assurance, or
internet-facing security. Jamal must approve this change to the identity
boundary before implementation is considered accepted.

Preserve the existing decision and approval contracts unless an explicit
versioned revision is approved. A Pydantic model is the source of truth for
each changed boundary; structural validation does not replace claim-scope,
approval, citation or business-rule checks.

## Proposed identity flow

```text
Browser -> POST /auth/login -> PostgreSQL reviewers
Browser <- short-lived bearer token <- API
Browser -> protected API route + bearer token -> current reviewer row
API -> claim/thread/action-scope check -> existing graph or 03B commit path
```

1. A bootstrap reviewer is provisioned from runtime-only environment
   configuration into the PostgreSQL reviewer registry. Password material is
   stored as a salted password hash, never plaintext.
2. `POST /auth/signup` is enabled only by explicit configuration. It creates a
   reviewer with a salted password hash and empty claim/action scopes; it does
   not issue a token or grant claim access. Duplicate reviewer IDs return a
   conflict. Access must be assigned separately.
3. `POST /auth/login` verifies an enabled reviewer and issues a signed,
   five-minute bearer token by default. JWT secret configuration is required
   when app-owned authentication is enabled. Pin the accepted algorithm and
   validate expiration; token identity is not authorization by itself.
4. On every protected request, resolve the token subject to the current
   enabled reviewer record. Database role, organization, claim scope, allowed
   action kinds and payout limit are authoritative so disablement or scope
   updates take effect without trusting client-supplied identity headers.
5. Apply the same reviewer authorization to claim listing/detail, triage,
   replay/snapshot, cancellation, approval and any write/commit operation.
   Empty claim scope means **no access**, never unrestricted access. Resolve
   thread ownership to its claim before replay, cancel or approve. The
   approval/commit path must use the same current reviewer record, not a
   separate stale or hard-coded reviewer map.
6. Keep simulated-header authentication only as an explicit test/development
   mode. It is off by default and cannot silently activate when production JWT
   configuration is missing.

The current frontend stores the bearer token in `localStorage`. This is
proposed only for the loopback-bound capstone demo and must be documented as
not production-ready because script execution can read it. Any externally
exposed deployment requires a separately approved cookie/CSRF or external
identity design. There is no refresh token: the token survives page refreshes
until its five-minute server-validated expiration, after which the user signs
in again. The `admin`/`admin123` bootstrap account is enabled only by
`AUTH_DEFAULT_ADMIN_ENABLED=true` in the local ignored `.env`; keep it
loopback-bound and never reuse these demo credentials.

## API and Pydantic contract boundary

- Keep request/response, SSE and MCP wire formats aligned with the approved
  examples and OpenAPI. `claim_version` and `proposal_version` are positive integers
  across the JSON result, SSE events, approval request and TypeScript DTOs, as
  shown in `docs/capstone/tdd/examples.json`; reject strings rather than
  coercing ambiguous versions.
- Derive the reviewer from the authenticated principal. Retain the current
  `X-Reviewer-ID`/body reviewer fields only as compatibility assertions that
  must exactly match the principal, or remove them in an explicitly versioned
  contract change.
- Apply `extra="forbid"` and strict parsing only at reviewed untrusted
  boundaries. Keep contextual checks explicit: supplied-clause membership,
  current claim/proposal version, reviewer scope, action authority and payout
  limits.
- Keep Pydantic parsing separate from authorization and side-effect checks.
  MCP receipts and SSE payloads must retain their documented shapes.

The implementation keeps the MCP content hash and LangGraph checkpoint ID
private. `api_claim_versions` maps each claim's current source fingerprint to a
positive integer revision, incrementing only when that fingerprint changes.
`triage_api_proposals` maps a `(thread_id, checkpoint_id)` pair to a
database-generated positive proposal version; a per-claim advisory lock
serializes new versions, while retries of the same pair reuse its version.
Approval re-reads the current claim fingerprint and checks both expected
integers against the current claim and proposal before resuming the graph.

## Evaluation-profile boundary

The read-only assessment route is for evaluation, not an interactive-user
feature. It must be disabled on interactive deployments through an explicit
configuration/profile boundary, use read-only tools and avoid durable
business writes. Authentication alone does not make an evaluation endpoint
safe to expose in the interactive profile. Its public claim revision may update
the version-mapping metadata only; it does not write claim, approval, outcome
or payout business state.

## Secrets and failure behavior

- JWT secret and bootstrap password are supplied only at runtime; fail startup
  or disable app-owned login explicitly when required secrets are absent.
- Do not log passwords, tokens, authorization headers, request bodies or JWT
  claims. Return generic invalid-credential errors.
- Reject invalid/expired tokens, disabled reviewers, missing scope and
  mismatched identities before reading or mutating claim/run state.
- Bound token lifetime and document revocation behavior. A disabled reviewer
  must lose access immediately on the next request.
- The default local application must not grant unrestricted claim access when
  reviewer configuration is empty.

## Acceptance and verification

1. Tests cover correct/incorrect passwords, malformed hashes, invalid/expired
   tokens, disabled users, missing secrets, explicit simulated-auth mode,
   sign-up hashing/empty scopes, duplicate sign-up and disabled sign-up.
2. Empty claim scope returns no claims and denies claim detail, triage,
   replay/snapshot, cancellation and approval. Cross-claim and cross-thread
   attempts are refused with no writes.
3. HTTP routes require an injected request/authenticated principal; avoid
   optional `Request = None` signatures and exercise authorization through
   FastAPI tests. Interactive deployment rejects the evaluation endpoint; the
   evaluation profile is read-only and cannot reach approval or payout writes.
4. Contract tests cover valid/invalid DTOs, extra fields, integer version types,
   OpenAPI/JSON/SSE parity, MCP receipt shape, citation scope and safe
   rejection before side effects.
5. Browser tests cover login, sign-up without automatic login, mismatched
   password rejection, expired-session/error behavior, sign-out and
   authorization failure without leaking token values. Document the
   localStorage limitation and keep deployment loopback-bound.
6. Run auth/API/frontend checks plus approval and PostgreSQL integration
   tests. Record candidate, commands, actual results and remaining limits on
   issue #24 and in the red-team evidence log.

## Alternatives and risks

The approved simulated reviewer ID is simpler and matches the frozen brief;
the proposed app-owned password/JWT path adds identity state, secrets,
bootstrap behavior and browser token risk. It is included only because Jamal
expanded issue #24 to include the current worktree. If time or threat-model
evidence is insufficient, keep the approved simulated identity and move this
implementation to a separate, approved future issue.

**Jamal's technical-design decision:** Approved 2026-12-22. TDD-owner review
and the acceptance checks above remain required before integration is complete.
