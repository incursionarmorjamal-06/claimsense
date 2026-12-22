-- TDD-02 clause schema — design proposal owned by Seat B, migration owned by R3 (db/).
-- Import via scripts/import_policy.py, which applies this file idempotently.

CREATE EXTENSION IF NOT EXISTS vector;

-- One row per (wording product, immutable revision): publication status and
-- the effective interval during which the wording may be cited.
CREATE TABLE IF NOT EXISTS policy_revisions (
    product          text        NOT NULL,
    revision         text        NOT NULL,
    -- product rows: the GENERAL revision bound at import; GENERAL rows: NULL
    general_revision text,
    status           text        NOT NULL CHECK (status IN ('published', 'unpublished')),
    effective_from   date,
    effective_to     date,
    source_checksum  text        NOT NULL,
    imported_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (product, revision)
);

-- One row per clause chunk. Unique key (product, revision, clause_id) keeps
-- identity stable across repeated imports of the same corpus.
CREATE TABLE IF NOT EXISTS policy_clauses (
    product          text        NOT NULL,
    revision         text        NOT NULL,
    clause_id        text        NOT NULL,
    ordinal          integer     NOT NULL,
    title            text        NOT NULL,
    text             text        NOT NULL,
    content_hash     text        NOT NULL,
    embedding_model  text        NOT NULL,
    embedding_dims   integer     NOT NULL,
    embedding        vector(256) NOT NULL,
    PRIMARY KEY (product, revision, clause_id)
);

CREATE INDEX IF NOT EXISTS policy_clauses_scope
    ON policy_clauses (product, revision);
