ALTER TABLE triage_starts
    ADD COLUMN IF NOT EXISTS cancel_requested boolean NOT NULL DEFAULT false;

CREATE TABLE triage_jobs (
    job_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thread_id text NOT NULL REFERENCES triage_starts(thread_id),
    kind text NOT NULL CHECK (kind IN ('start', 'resume')),
    payload jsonb NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'leased', 'done', 'failed')),
    lease_owner text,
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL))
);

CREATE UNIQUE INDEX triage_jobs_active_thread
    ON triage_jobs (thread_id) WHERE status IN ('pending', 'leased');

CREATE INDEX triage_jobs_claimable
    ON triage_jobs (lease_until) WHERE status IN ('pending', 'leased');

GRANT SELECT, INSERT, UPDATE ON triage_jobs TO claimsense_api_runtime;
GRANT USAGE ON SEQUENCE triage_jobs_job_id_seq TO claimsense_api_runtime;
GRANT UPDATE (cancel_requested) ON triage_starts TO claimsense_api_runtime;
