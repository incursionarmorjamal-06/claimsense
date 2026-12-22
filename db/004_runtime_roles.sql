DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'claimsense_api_runtime') THEN
        CREATE ROLE claimsense_api_runtime NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'claimsense_evidence_runtime') THEN
        CREATE ROLE claimsense_evidence_runtime NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'claimsense_decision_runtime') THEN
        CREATE ROLE claimsense_decision_runtime NOLOGIN;
    END IF;
END
$$;

ALTER ROLE claimsense_api_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE claimsense_evidence_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE claimsense_decision_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

DO $$
BEGIN
    EXECUTE format(
        'GRANT USAGE ON SCHEMA %I TO claimsense_api_runtime, '
        'claimsense_evidence_runtime, claimsense_decision_runtime',
        current_schema()
    );
END
$$;

GRANT SELECT (claim_id, claim_version, status) ON claims TO claimsense_api_runtime;
GRANT SELECT ON outcomes TO claimsense_api_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE
    ON triage_runs, claim_event_counters, claim_events,
       claim_proposals, approvals, audit_events, delivery_outbox,
       triage_checkpoint_quarantine
    TO claimsense_api_runtime;
GRANT USAGE, SELECT ON SEQUENCE audit_events_audit_id_seq TO claimsense_api_runtime;

GRANT SELECT ON claims, policy_records, claim_history
    TO claimsense_evidence_runtime;

GRANT SELECT (claim_id, claim_version) ON claims TO claimsense_decision_runtime;
GRANT SELECT, INSERT ON outcomes TO claimsense_decision_runtime;
GRANT SELECT, INSERT ON payout_intents TO claimsense_decision_runtime;

CREATE SCHEMA IF NOT EXISTS claimsense_checkpoints
    AUTHORIZATION claimsense_api_runtime;
GRANT USAGE, CREATE ON SCHEMA claimsense_checkpoints TO claimsense_api_runtime;
