CREATE TABLE IF NOT EXISTS triage_starts (
    claim_id text NOT NULL,
    request_key text NOT NULL,
    thread_id text NOT NULL UNIQUE,
    PRIMARY KEY (claim_id, request_key)
);

CREATE TABLE IF NOT EXISTS triage_events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thread_id text NOT NULL REFERENCES triage_starts(thread_id),
    event text NOT NULL,
    payload jsonb NOT NULL
);

CREATE INDEX IF NOT EXISTS triage_events_thread_seq ON triage_events(thread_id, seq);

CREATE TABLE IF NOT EXISTS outcomes (
    action_id text PRIMARY KEY,
    claim_id text NOT NULL,
    claim_version text NOT NULL,
    payload jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (claim_id, claim_version)
);

CREATE TABLE IF NOT EXISTS payout_intents (
    action_id text PRIMARY KEY REFERENCES outcomes(action_id),
    amount bigint NOT NULL CHECK (amount > 0),
    state text NOT NULL
);
