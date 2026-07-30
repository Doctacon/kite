Status: active
Created: 2026-07-30
Updated: 2026-07-30

# Kite Is the Cross-Source Context Layer

## Decision

Kite owns cataloging, routing, evidence, concepts, relationships, governance,
and operator review across many source indexes. Buoy owns one source to one
reviewed index.

Durable raw and modeled data remains in a database, warehouse, or object store.
Turbopuffer is a derived search/evidence plane, not the authoritative record
for source bytes, ingestion checkpoints, accepted taxonomy, or production Data
Vault structures.

Kite consumes a versioned Buoy apply receipt and never imports Buoy's private
plan schema. It preserves full source/version provenance and append-only
receipt history under a non-secret provider connection identity. Context
proposals retain content-addressed evidence references and require review
before publication.

## Consequences

Provider adapters sit behind explicit ports. Legacy `buoy-*` control namespaces
are migration inputs only. No prefix cleanup, autonomous production modeling,
or provider mutation is authorized by this decision.
