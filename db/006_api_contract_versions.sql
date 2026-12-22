CREATE TABLE IF NOT EXISTS api_claim_versions (
    claim_id text PRIMARY KEY,
    source_fingerprint text NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS triage_api_proposals (
    proposal_version bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id text NOT NULL,
    thread_id text NOT NULL REFERENCES triage_starts(thread_id),
    checkpoint_id text NOT NULL,
    claim_version bigint NOT NULL CHECK (claim_version > 0),
    source_fingerprint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (thread_id, checkpoint_id)
);

CREATE INDEX IF NOT EXISTS triage_api_proposals_claim_version
    ON triage_api_proposals(claim_id, proposal_version DESC);

GRANT SELECT, INSERT, UPDATE ON api_claim_versions TO claimsense_api_runtime;
GRANT SELECT, INSERT ON triage_api_proposals TO claimsense_api_runtime;
GRANT USAGE, SELECT ON SEQUENCE triage_api_proposals_proposal_version_seq
    TO claimsense_api_runtime;
