CREATE TABLE IF NOT EXISTS reviewers (
    reviewer_id text PRIMARY KEY,
    password_hash text NOT NULL,
    organization text NOT NULL,
    role text NOT NULL CHECK (role IN ('reviewer', 'admin')),
    enabled boolean NOT NULL DEFAULT true,
    claim_ids text[] NOT NULL DEFAULT '{}'::text[],
    action_kinds text[] NOT NULL DEFAULT '{}'::text[],
    payout_limit bigint NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);

DO $$
BEGIN
    EXECUTE format(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON reviewers TO claimsense_api_runtime'
    );
END
$$;
