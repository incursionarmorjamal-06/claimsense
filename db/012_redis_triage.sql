ALTER TABLE triage_jobs
    ADD COLUMN resume_checkpoint text,
    ADD COLUMN published_at timestamptz,
    ADD COLUMN publish_attempts integer NOT NULL DEFAULT 0;

CREATE UNIQUE INDEX triage_jobs_resume_checkpoint
    ON triage_jobs (thread_id, resume_checkpoint) WHERE resume_checkpoint IS NOT NULL;

ALTER TABLE triage_starts ADD COLUMN assessment_started boolean NOT NULL DEFAULT false;
GRANT UPDATE (assessment_started) ON triage_starts TO claimsense_api_runtime;
