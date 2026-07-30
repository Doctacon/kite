Status: active
Created: 2026-07-30
Updated: 2026-07-30

# Initial Context Contracts

1. Accept only a successful approved Buoy apply with
   `receipt_schema_version=1`, committed local state, and applied content.
2. Require a non-secret provider connection identity, preserve the complete
   source descriptor, and append receipt history without changing the content
   namespace.
3. Apply enabled, connection, region, embedding model, precision, and dimension
   gates before routing.
4. Fuse lexical and semantic route ranks deterministically with RRF.
5. Federated results preserve namespace-qualified identity and compare local
   ranks, not raw cross-index scores.
6. Evidence snapshot IDs are deterministic over sorted references containing
   exact apply/artifact identities and canonical content hashes. A live adapter
   must verify those bindings before snapshot creation.
7. All initial tests are provider-free and credential-free.
8. Legacy Buoy evidence and catalog namespaces are never mutated.
9. Live routing requires an authorization adapter; publication accepts only
   assertions already marked accepted.
