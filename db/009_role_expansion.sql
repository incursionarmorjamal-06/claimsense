ALTER TABLE reviewers DROP CONSTRAINT IF EXISTS reviewers_role_check;
ALTER TABLE reviewers
    ADD CONSTRAINT reviewers_role_check
    CHECK (role IN ('reviewer', 'leader', 'dev', 'admin'));
