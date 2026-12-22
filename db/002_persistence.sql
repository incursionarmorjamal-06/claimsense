CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE TABLE IF NOT EXISTS claims (
    claim_id text PRIMARY KEY,
    claim_version text NOT NULL,
    status text NOT NULL DEFAULT 'open',
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    dataset_revision text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dataset_revisions (
    dataset_revision text PRIMARY KEY,
    content_hash text NOT NULL UNIQUE,
    status text NOT NULL CHECK (status IN ('staging', 'active', 'retired')),
    imported_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE claims
    ADD CONSTRAINT claims_dataset_revision_fk
    FOREIGN KEY (dataset_revision) REFERENCES dataset_revisions(dataset_revision);

CREATE TABLE IF NOT EXISTS dataset_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    dataset_revision text NOT NULL REFERENCES dataset_revisions(dataset_revision)
);

CREATE TABLE IF NOT EXISTS policy_records (
    policy_number text PRIMARY KEY,
    product text NOT NULL,
    policy_version text NOT NULL,
    payload jsonb NOT NULL,
    dataset_revision text NOT NULL REFERENCES dataset_revisions(dataset_revision)
);

CREATE TABLE IF NOT EXISTS claim_history (
    customer_id text NOT NULL,
    historical_claim_id text NOT NULL,
    claim_date date NOT NULL,
    payload jsonb NOT NULL,
    dataset_revision text NOT NULL REFERENCES dataset_revisions(dataset_revision),
    PRIMARY KEY (customer_id, historical_claim_id)
);

CREATE INDEX IF NOT EXISTS claim_history_customer_date
    ON claim_history (customer_id, claim_date);

REVOKE ALL ON TABLE claims, policy_records, claim_history FROM PUBLIC;

CREATE TABLE IF NOT EXISTS triage_runs (
    run_id text PRIMARY KEY,
    claim_id text NOT NULL REFERENCES claims(claim_id),
    request_id text NOT NULL UNIQUE,
    thread_id text NOT NULL UNIQUE,
    claim_version text NOT NULL,
    status text NOT NULL CHECK (
        status IN ('running', 'awaiting_approval', 'halted', 'rejected', 'completed')
    ),
    lease_epoch bigint NOT NULL DEFAULT 0 CHECK (lease_epoch >= 0),
    lease_until timestamptz,
    started_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (claim_id, run_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS triage_runs_one_active_per_claim
    ON triage_runs (claim_id)
    WHERE status IN ('running', 'awaiting_approval');

CREATE TABLE IF NOT EXISTS claim_event_counters (
    claim_id text PRIMARY KEY REFERENCES claims(claim_id),
    last_sequence bigint NOT NULL DEFAULT 0 CHECK (last_sequence >= 0)
);

CREATE TABLE IF NOT EXISTS claim_events (
    claim_id text NOT NULL,
    sequence bigint NOT NULL CHECK (sequence > 0),
    run_id text NOT NULL,
    event_key text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (claim_id, sequence),
    UNIQUE (run_id, event_key),
    FOREIGN KEY (claim_id, run_id) REFERENCES triage_runs(claim_id, run_id)
);

CREATE TABLE IF NOT EXISTS claim_proposals (
    proposal_id text PRIMARY KEY,
    claim_id text NOT NULL,
    run_id text NOT NULL,
    source_claim_version text NOT NULL,
    proposal_version integer NOT NULL CHECK (proposal_version > 0),
    action_hash text NOT NULL,
    payload jsonb NOT NULL,
    citations jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (claim_id, proposal_version),
    UNIQUE (proposal_id, claim_id, source_claim_version, proposal_version),
    FOREIGN KEY (claim_id, run_id) REFERENCES triage_runs(claim_id, run_id)
);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id text PRIMARY KEY,
    proposal_id text NOT NULL,
    claim_id text NOT NULL,
    source_claim_version text NOT NULL,
    proposal_version integer NOT NULL,
    action_hash text NOT NULL,
    reviewer_id text NOT NULL,
    expires_at timestamptz NOT NULL,
    status text NOT NULL CHECK (
        status IN ('pending', 'approved', 'rejected', 'revoked', 'consumed')
    ),
    request_id text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    consumed_at timestamptz,
    FOREIGN KEY (proposal_id, claim_id, source_claim_version, proposal_version)
        REFERENCES claim_proposals(proposal_id, claim_id, source_claim_version, proposal_version)
);

CREATE TABLE IF NOT EXISTS audit_events (
    audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id text NOT NULL REFERENCES claims(claim_id),
    run_id text REFERENCES triage_runs(run_id),
    approval_id text REFERENCES approvals(approval_id),
    action_id text,
    event text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS delivery_outbox (
    action_id text PRIMARY KEY,
    outcome_id text NOT NULL REFERENCES outcomes(action_id),
    action_kind text NOT NULL,
    lease_epoch bigint NOT NULL DEFAULT 0 CHECK (lease_epoch >= 0),
    lease_until timestamptz,
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    delivery_state text NOT NULL DEFAULT 'PENDING' CHECK (
        delivery_state IN ('PENDING', 'IN_FLIGHT', 'SUCCEEDED', 'UNKNOWN', 'FAILED')
    ),
    receipt jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (outcome_id, action_kind)
);

CREATE INDEX IF NOT EXISTS delivery_outbox_due
    ON delivery_outbox (delivery_state, next_attempt_at);

CREATE TABLE IF NOT EXISTS policy_revisions (
    product text NOT NULL,
    revision text NOT NULL,
    general_revision text,
    status text NOT NULL CHECK (status IN ('published', 'unpublished')),
    effective_from date,
    effective_to date,
    source_checksum text NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (product, revision),
    CHECK (effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from)
);

-- The extension may already live outside the application's search path.
DO $$
DECLARE
    vector_schema name;
BEGIN
    SELECT n.nspname INTO STRICT vector_schema
    FROM pg_extension AS e
    JOIN pg_namespace AS n ON n.oid = e.extnamespace
    WHERE e.extname = 'vector';

    EXECUTE format($ddl$
        CREATE TABLE IF NOT EXISTS policy_clauses (
            product text NOT NULL,
            revision text NOT NULL,
            clause_id text NOT NULL,
            ordinal integer NOT NULL,
            title text NOT NULL,
            text text NOT NULL,
            content_hash text NOT NULL,
            embedding_model text NOT NULL,
            embedding_dims integer NOT NULL,
            embedding %I.vector(256) NOT NULL,
            PRIMARY KEY (product, revision, clause_id),
            FOREIGN KEY (product, revision) REFERENCES policy_revisions(product, revision)
        )
    $ddl$, vector_schema);
END
$$;

CREATE INDEX IF NOT EXISTS policy_clauses_scope
    ON policy_clauses (product, revision);
