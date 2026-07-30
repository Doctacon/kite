# Kite

Kite is a context layer for discovering, relating, and governing knowledge
across a company. It starts where [Buoy](https://github.com/Doctacon/buoy)
stops.

Buoy turns one source into one reviewed search index. Kite catalogs many of
those indexes, routes questions across them, preserves evidence provenance, and
builds reviewable concepts and relationships that can inform semantic models
and Data Vault 2.0 designs.

Kite is not the raw system of record and it does not make autonomous warehouse
changes. Source data belongs in durable storage loaded by tools such as dlt;
Turbopuffer is a derived search and evidence plane; approved models are
published into the warehouse and transformation layer.

This repository is an early extraction from Buoy. The first slice provides:

- a validated handoff from a Buoy apply receipt to a Kite corpus card;
- deterministic compatibility filtering and hybrid route planning;
- namespace-qualified reciprocal-rank fusion;
- content-addressed evidence-reference contracts and deterministic snapshot
  identities;
- architecture and migration records for the larger context-layer system.

## Development

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
python -m kite_context --help
```

The bootstrap has no live provider adapter, authorization implementation, or
production publisher yet. See [Architecture](docs/architecture.md), [Buoy extraction
provenance](docs/provenance.md), and [legacy evidence recovery
boundaries](docs/legacy-evidence-recovery.md).
