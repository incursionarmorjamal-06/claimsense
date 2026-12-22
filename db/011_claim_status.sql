GRANT UPDATE (status) ON claims TO claimsense_decision_runtime;
GRANT INSERT ON claims TO claimsense_api_runtime;
GRANT SELECT ON dataset_state TO claimsense_api_runtime;

UPDATE claims SET status='approved'
WHERE status='open' AND EXISTS (SELECT 1 FROM outcomes WHERE outcomes.claim_id=claims.claim_id);
