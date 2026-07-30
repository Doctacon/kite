# Buoy extraction provenance

Kite was separated from
[Doctacon/buoy](https://github.com/Doctacon/buoy) on 2026-07-30.

The extraction decision used Buoy commit
`7d359f344348289fef75e8a53c9bfc258c5d9c17` as its source boundary. The new
repository starts with a clean history; this document is the durable link back
to the original implementation history.

The first Kite contracts are derived from these Buoy capabilities:

- namespace-card validation and semantic routing;
- namespace-qualified reciprocal-rank fusion;
- remote catalog and evidence-snapshot design;
- Command Center catalog, search, graph, and durable-job boundaries.

The initial code intentionally does not copy Buoy's crawler, database adapters,
chunker, compact plan/apply engine, applied-state implementation, or
single-namespace retriever. Those remain Buoy responsibilities.

Original Buoy source and Kite are Apache-2.0 licensed. When larger historical
modules are ported, commits should identify their Buoy source path and commit
and preserve applicable attribution.

Historical Buoy `.10x` records are design provenance, not automatically active
Kite authority. Kite must ratify its own decisions before provider mutation or
production rollout.
