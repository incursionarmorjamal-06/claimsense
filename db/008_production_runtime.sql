GRANT SELECT ON schema_migrations TO claimsense_api_runtime;
GRANT SELECT, INSERT ON triage_starts, triage_events TO claimsense_api_runtime;
GRANT USAGE ON SEQUENCE triage_events_seq_seq TO claimsense_api_runtime;
GRANT SELECT ON policy_clauses, policy_revisions TO claimsense_api_runtime;
