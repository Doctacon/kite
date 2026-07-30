Status: recorded
Created: 2026-07-30
Updated: 2026-07-30
Relates-To: .10x/tickets/done/2026-07-30-bootstrap-kite-from-buoy.md, .10x/specs/initial-context-contracts.md

# Kite Bootstrap

## What was observed

Kite was bootstrapped on `codex/bootstrap-kite` from the public repository's
initial commit `101e46cfd70bc21cd5f46aef4d863b29f7ee6cc5`. Its design provenance
points to Buoy commit `7d359f344348289fef75e8a53c9bfc258c5d9c17`,
but Kite starts with clean repository history.

The first implementation is provider-neutral and credential-free. It contains:

- a strict parser for Buoy receipt schema v1, including exact source
  descriptors, content-apply/state-commit proof, non-secret provider
  connection identity, artifact hash, vector dimensions, and ranking contract;
- append-only receipt history separated from explicit corpus-card activation;
- hard connection, region, embedding-model, precision, and dimension gates;
- deterministic lexical/semantic routing with finite-score and duplicate-card
  rejection;
- namespace-qualified cross-index RRF that rejects invalid parameters,
  duplicate namespace groups, mismatched namespaces, and duplicate qualified
  row identities;
- content-addressed evidence references and order-independent snapshot IDs;
- deny-by-default authorization, evidence-repository, Buoy-indexer, and
  accepted-only publication ports.

The architecture records durable databases, warehouses, and object storage as
the source-of-record plane; Buoy and Turbopuffer as rebuildable per-source
search projections; and Kite as the catalog, routing, evidence, review, and
publication-control plane. Data Vault structures are proposals backed by
source evidence and profiling, never conclusions drawn from vector clusters
alone.

## Validation

All validation was local and provider-free:

- Python 3.11 unittest discovery: 15 tests passed.
- Python 3.13 unittest discovery: 15 tests passed.
- `uv lock --check`: one package resolved; pass.
- `uv build`: built
  `kite_context-0.1.0-py3-none-any.whl` and
  `kite_context-0.1.0.tar.gz`.
- Archive inspection: current federated implementation and Apache-2.0 LICENSE
  present in both archives; `.10x` records absent.
- Clean installed-wheel smoke: public contract imports, `kite --help`,
  `kite --version`, and invalid-RRF rejection passed.
- `git diff --check`: pass.

## Side-effect boundary

No Turbopuffer, warehouse, database, object-store, or other provider call was
made. No legacy `buoy-*` namespace was listed, read, repaired, migrated, or
deleted. No production model was published. The public repository and task
branch were created as explicitly authorized; no merge or release occurred.

## Limits

The bootstrap has no live provider adapter, identity-provider integration,
durable catalog implementation, extraction worker, model/LLM pipeline,
operator UI, or production publisher. Evidence references are contracts only;
a future adapter must verify their exact source/apply/content bindings before
snapshot creation. Legacy incomplete Buoy evidence remains untouched and
requires a separately approved exact-ID inventory and recovery plan.
