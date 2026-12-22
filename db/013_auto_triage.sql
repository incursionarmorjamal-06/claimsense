CREATE TABLE auto_triage_preferences (
    reviewer_id text PRIMARY KEY REFERENCES reviewers(reviewer_id) ON DELETE CASCADE
);

ALTER TABLE triage_starts
    ADD COLUMN source_version text,
    ADD COLUMN automatic boolean NOT NULL DEFAULT false;

GRANT SELECT, INSERT, DELETE ON auto_triage_preferences TO claimsense_api_runtime;
