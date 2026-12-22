CREATE TABLE payout_outbox (
    action_id text PRIMARY KEY REFERENCES outcomes(action_id),
    amount bigint NOT NULL CHECK (amount > 0),
    destination_ref text NOT NULL,
    delivery_state text NOT NULL DEFAULT 'PENDING'
        CHECK (delivery_state IN ('PENDING', 'IN_FLIGHT', 'SUCCEEDED', 'UNKNOWN', 'FAILED')),
    lease_epoch bigint NOT NULL DEFAULT 0,
    lease_until timestamptz,
    attempt_count integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    receipt text
);

CREATE INDEX payout_outbox_due ON payout_outbox (delivery_state, next_attempt_at);

CREATE TABLE payout_delivery_audit (
    action_id text NOT NULL REFERENCES payout_outbox(action_id),
    lease_epoch bigint NOT NULL,
    state text NOT NULL,
    receipt text,
    PRIMARY KEY (action_id, lease_epoch, state)
);
CREATE TABLE payout_delivery_events (LIKE payout_delivery_audit INCLUDING ALL);

GRANT SELECT ON payout_outbox TO claimsense_api_runtime;
GRANT SELECT, INSERT, UPDATE ON payout_outbox TO claimsense_decision_runtime;
GRANT INSERT ON payout_delivery_audit, payout_delivery_events TO claimsense_decision_runtime;
GRANT SELECT ON api_claim_versions, triage_api_proposals, claim_proposals TO claimsense_decision_runtime;
GRANT SELECT, UPDATE (status, consumed_at) ON approvals TO claimsense_decision_runtime;
GRANT SELECT, UPDATE (status) ON triage_runs TO claimsense_decision_runtime;
GRANT INSERT ON audit_events TO claimsense_decision_runtime;
GRANT USAGE ON SEQUENCE audit_events_audit_id_seq TO claimsense_decision_runtime;
GRANT SELECT (reviewer_id, organization, role, enabled, claim_ids, action_kinds, payout_limit)
    ON reviewers TO claimsense_decision_runtime;
