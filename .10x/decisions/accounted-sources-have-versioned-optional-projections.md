Status: active
Created: 2026-07-31
Updated: 2026-07-31

# Accounted Sources Have Versioned Optional Projections

## Decision

Kite distinguishes a source system, a bounded source asset, an immutable or
honestly classified source version, and any derived search projection of that
version.

A source is accounted for when Kite records its identity, owner or unresolved
ownership, authority scope, policy classification, and one explicit coverage
disposition. Indexing is optional. The initial coverage dispositions are:

- `discovered`;
- `registered`;
- `unavailable`;
- `intentionally_excluded`;
- `retired`.

Durable source versions remain authoritative. A source version records a
content or schema manifest, durable locator, acquisition/run provenance, and a
reproducibility grade of `immutable`, `rebuildable`, or `observed`. Kite must
not describe a mutable relation observed at one time as an immutable snapshot.

Buoy projections are derived representations. Kite records the requested
projection specification, every attempt, every immutable receipt/version, and
a separately mutable activation pointer. One projection generation binds one
source version to one explicit provider-connection, region, and namespace
target. Every vector generation explicitly declares whether it is fixture-only
and binds one exact expected artifact, embedding, and ranking contract. Kite
never relies on Buoy's implicit namespace or model selection.

Projection activation and rollback are pointer changes in Kite. They never
authorize remote deletion. An immutable real version is initially
`applied_unverified`; its separate terminal verification outcome is `verified`
or `quarantined`. Production activation requires the independent `verified`
event. A `simulated_fixture` version is restricted to local evaluation, cannot
receive independent verification, and cannot activate in production. Activation
pointers are independent for production and local-evaluation scopes. Kite
preserves and revalidates the canonical raw receipt payload rather than treating
a normalized summary as apply proof. Lifecycle timestamps are causally
nondecreasing across source-version predecessors, spec creation, attempt events,
receipt, projection version, verification, and activation. A populated
development schema-v1 projection lifecycle fails closed
on schema-v2 open and requires a local catalog rebuild; Kite does not reinterpret
its former verification or scope semantics.

Interrupted attempts and unknown or partially applied provider targets remain
non-activatable. Automatic provider reconciliation, recovery, or quarantine of
those targets is not implemented; a terminal `quarantined` event applies only
to an already-recorded immutable version that failed independent verification.

## Consequences

The canonical catalog belongs in a transactional store. Turbopuffer may hold a
rebuildable routing projection, but it is never the source inventory.

Database relations, files, websites, streams, and namespaces may all provide
evidence through provider-specific adapters without being flattened into one
storage abstraction. Every evidence item must still resolve to an exact source
version.

Incompatible source, region, or declared projection-contract changes create a
new projection generation. A versioned chunking contract is not yet present in
schema-v1 receipts, so Kite does not claim to enforce chunking compatibility.
The previous active generation remains available for same-scope rollback until
a separately approved retirement operation.

This decision does not authorize provider calls, namespace creation or
deletion, source acquisition, or production publication.
