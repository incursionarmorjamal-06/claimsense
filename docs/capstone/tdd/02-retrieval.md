# TDD 02 — Policy retrieval

**Approved by Jamal · R2 · Seat B · [Issue #3](https://github.com/incursionarmorjamal-06/claimsense/issues/3) · Named owner pending.** [Ownership and shared contracts](README.md)

## Scope and design

Implement BRD in-scope outcome 4 and architecture principle 6 in `backend/app/retrieval/`. Design the clause schema for R3's migration and own the policy import script and retrieval queries. The input is a published corpus plus a scope resolved from the claim's policy. Return both all applicable citation candidates and the ranked subset used for evidence. Each result carries stable clause ID, version and content hash.

Filter by published status, product or applicable GENERAL scope, version and effective date before scoring. Version the import and rebuild embeddings when the source content or embedding model changes. Importing the same corpus repeatedly should preserve identity. Agree a key-free test strategy with R7 using deterministic embeddings or an explicitly selected lexical fallback within the same scope. On unknown scope or missing applicable clauses, return a typed failure to R1. Restrict imports to policy wording sources and exclude claimant data and evaluation labels.

## Version and ranking contract

The [generator](../../../scripts/generate_claims_data.py) supplies policy dates and markdown headings. Supply a separate import manifest mapping product and GENERAL wording files to publication status, effective interval and immutable revision derived from source checksums. Bind the selected revision to each policy at import. Reject ambiguous or absent bindings. Resolve wording by the bound policy term even for an out-of-period claim so GEN-1.1 remains citable. Build the retrieval scope with `scope_for_policy(policy)`, which uses the bound revision and policy inception date. Check incident eligibility separately in R1.

Chunk on clause headings. Use a unique key of product, revision and clause ID. Persist text, content hash, embedding model, dimensions and vector. Filter scope first, rank by cosine distance with clause ID as tie-break, return up to five hits plus the complete scoped clause map. Start with exact pgvector search for this small corpus. Test deterministic vectors for plumbing and compare lexical BM25 baseline and candidate retrieval on the same frozen queries. Report top-five deciding-clause recall separately from full-map citation validity.

## Acceptance and handoff

Run `python -m pytest tests/test_retrieval_eval.py -q` and extend retrieval tests against PostgreSQL/pgvector. Include an expired version, an unpublished clause, another product, an applicable GENERAL clause, and a deciding clause outside the top ranked hits. Hand R1/R3 citation fixtures and R7 the repeatable import command. Verify the same corpus and scope reproduce the cited IDs and hashes after restart.
