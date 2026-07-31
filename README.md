# Kite

Kite is a context layer for discovering, relating, and governing knowledge
across a company. It starts where [Buoy](https://github.com/Doctacon/buoy)
stops.

Buoy turns one explicit source into one reviewed search index. Kite catalogs
source systems and versions whether or not they are indexed, federates direct
and projected retrieval, preserves evidence provenance, and builds reviewable
concepts and relationships that can inform semantic models and Data Vault 2.0
designs.

Kite is not the raw system of record and it does not make autonomous warehouse
changes. Source data belongs in durable storage loaded by tools such as dlt;
Turbopuffer is a derived search and evidence plane; approved models are
intended for separately approved publication into warehouse, analytics, or
transformation layers.

This repository is an early extraction from Buoy. The current provider-free
vertical slice provides:

- a validated handoff that preserves the complete raw Buoy schema-v1 apply
  receipt alongside its normalized Kite view;
- provider-neutral source, asset, version, and projection-target identities,
  plus a Buoy schema-v1 receipt adapter and append-only SQLite lifecycle;
- independent projection-verification outcomes and separate production versus
  local-evaluation activation histories;
- deterministic compatibility filtering and hybrid route planning;
- namespace-qualified reciprocal-rank fusion;
- content-addressed evidence, context-build, and proposal contracts;
- typed, independently reviewable claims for concepts, taxonomy alignments,
  relationships, business keys, and named Data Vault components;
- dependency-closed, export-only governed context releases with mandatory
  source, catalog, evidence, and review provenance closure;
- a loopback-only operator workbench that makes accepted, needs-changes,
  rejected, and dependency-blocked pending claims visible; and
- a bounded Databox rehearsal that federates a simulated Buoy projection of an
  eBird document with a SQL-backed bounded scan of a durable GBIF relation and
  in-process lexical ranking, without provider calls.

The slice deliberately stops short of live source acquisition, live Buoy or
Turbopuffer calls, production authentication/policy enforcement, structural
profiling over complete histories, and publication into a semantic layer or
Data Vault implementation. It also does not yet provide resumable review,
standalone durable export for an all-rejected review session, warehouse-scale
SQL pushdown, or a context-release rollback pointer.

## Try the local Databox rehearsal

The command below reads caller-owned Databox VCR captures, writes only
sanitized derivatives and a local catalog under the selected output directory,
requires an explicit local privacy/license approval, and then leaves every
business-context proposal pending for operator review:

```bash
kite databox-pilot \
  --checkout /path/to/databox \
  --ebird-observations packages/databox-sources/tests/ebird/cassettes/test_resources/test_recent_observations_returns_rows.yaml \
  --ebird-taxonomy packages/databox-sources/tests/ebird/cassettes/test_resources/test_recent_observations_returns_rows.yaml \
  --gbif-occurrences packages/databox-sources/tests/gbif/cassettes/test_resources/test_occurrences_resource_fetches_public_search_endpoint.yaml \
  --checkout-revision DATABOX_COMMIT_SHA \
  --source-observed-at 2026-07-31T12:00:00Z \
  --privacy-review-status approved_for_local_test \
  --license-review-status approved_for_local_test \
  --ebird-license "Reviewed caller-owned eBird capture; local evaluation only" \
  --gbif-license "Reviewed record-level licenses in the bounded GBIF capture" \
  --policy-reviewed-at 2026-07-31T12:30:00Z \
  --output /tmp/kite-databox-pilot \
  --serve
```

Open `http://127.0.0.1:8765`. Review actions create immutable decisions in the
local session. The release page can write an accepted-subset JSON manifest to
the output directory; mixed rejected, needs-changes, and pending items are
retained in its separate review ledger. It cannot publish the manifest. Stop
the workbench with Ctrl-C.

See [Databox pilot](docs/databox-pilot.md) for the data boundary and current
limitations.

## Development

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python -m kite_context --help
```

Kite still has no live provider adapter, authorization implementation, or
production publisher. See [Architecture](docs/architecture.md), [context
model](docs/context-model.md), [Buoy extraction provenance](docs/provenance.md),
and [legacy evidence recovery boundaries](docs/legacy-evidence-recovery.md).
