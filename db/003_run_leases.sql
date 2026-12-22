ALTER TABLE triage_runs
    ADD COLUMN lease_owner text,
    ADD CONSTRAINT triage_runs_lease_pair
        CHECK ((lease_owner IS NULL) = (lease_until IS NULL));

CREATE INDEX triage_runs_expired_lease
    ON triage_runs (lease_until, started_at)
    WHERE status = 'running';

CREATE TABLE triage_checkpoint_quarantine (
    run_id text PRIMARY KEY REFERENCES triage_runs(run_id),
    thread_id text NOT NULL,
    reason text NOT NULL,
    quarantined_at timestamptz NOT NULL DEFAULT now()
);
