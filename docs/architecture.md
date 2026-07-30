# Architecture

This document defines the target architecture. The bootstrap repository
implements provider-neutral contracts only; live catalog storage, policy
enforcement, provider verification, workers, and the operator UI remain future
work.

## The boundary

Kite is the context and governance layer, not the universal ingestion engine.
The durable system of record and the search/evidence plane solve different
problems:

```mermaid
flowchart LR
    A["Operational sources"] --> B["Extraction and loading (dlt/connectors)"]
    B --> C["Durable raw and modeled data"]
    A --> D["Buoy: one source to one reviewed index"]
    C --> D
    D --> E["Turbopuffer content namespaces"]
    E --> F["Kite catalog and route planning"]
    F --> G["Evidence snapshots"]
    G --> H["Concepts, mentions, and assertions"]
    H --> I["Human review and policy"]
    I --> J["Approved semantic and Data Vault proposals"]
    J --> C
```

Raw bytes, change history, replay, reconciliation, and warehouse facts belong
in durable storage. Turbopuffer namespaces are rebuildable search projections.
Kite can use them to discover language and relationships quickly, but it must
always retain evidence pointers back to an immutable source/version identity.

## Components

### Source and storage plane

Connector tooling extracts APIs, databases, files, streams, and web sources
into durable raw storage. It owns checkpoints, schema drift, retries, and
replay. dlt is a natural orchestration component here; Scrapling remains useful
for web acquisition. Neither has to become Kite's catalog.

### Buoy indexing plane

Buoy receives one source boundary and produces one reviewed Turbopuffer index.
Its apply receipt is the integration event. The receipt binds source identity,
namespace, region, plan/apply identities, artifact hash, embedding contract,
ranking contract, and write counts.

Kite never reaches into Buoy's private plan representation. It consumes a
versioned receipt and calls a future public single-index search/snapshot API.

### Kite control plane

Kite keeps append-only receipt history per non-secret provider connection,
region, and namespace. The active corpus card adds organization-owned
descriptions, aliases, and tags. The target catalog will also add policy,
stewardship, and visibility. Any live router must call a deny-by-default
authorization adapter before relevance work; the bootstrap defines that port
but does not implement an identity provider. Routing then applies hard
connection/region/embedding compatibility gates and combines lexical and
semantic relevance. Federated search preserves the full provider connection,
region, and namespace in every evidence identity and fuses local ranks instead
of comparing unrelated raw scores.

The first reserved Kite namespace is
`kite-source-index-catalog-v1`. Legacy `buoy-routing-catalog-v1` data is
read-only migration input, never silently reinterpreted.

### Evidence and context plane

A future context build selects explicit, compatible index versions. Before
creating a snapshot, its provider adapter must verify every row belongs to the
receipt's exact apply/index version and persist either canonical row bytes or a
canonical content hash with the full source, artifact, connection, region, and
namespace binding. Only those content-addressed references may be frozen into
an evidence snapshot. Later stages derive:

- mentions: a term in one exact source row;
- concepts: candidate canonical meanings with aliases;
- assertions: typed, directional claims backed by one or more mentions;
- policies: ownership, sensitivity, confidence, and review state;
- mappings: proposed business keys, hubs, links, satellites, metrics, and
  semantic-model fields.

Every derived object is versioned and can be traced back to its snapshot.
Models may propose; people approve. Rejected proposals remain evidence rather
than disappearing.

### Publication plane

Approved context is published to the durable analytics control plane: dbt
metadata, a warehouse catalog, semantic-model definitions, or Data Vault
automation inputs. Kite should generate a proposal and validation report, not
directly mutate production tables as part of discovery.

## How this guides Data Vault 2.0

Kite should not infer a vault solely from vector clusters. It should combine:

1. durable source metadata and lineage;
2. repeated business terms and record-level evidence;
3. candidate business keys and their stability over time;
4. observed relationships across systems;
5. source-system change semantics;
6. steward review.

That produces reviewable recommendations:

- a stable cross-system business identity may be a Hub candidate;
- an evidenced relationship among identities may be a Link candidate;
- descriptive or historized attributes may be Satellite candidates;
- source-record provenance and load timing remain mandatory technical
  metadata.

Semantic similarity is a discovery signal, not a uniqueness constraint or
referential-integrity proof. SQL profiling and source reconciliation must
validate every structural recommendation.

## Deployment shape

Kite should eventually have four independently scalable services:

- connector/orchestration adapters;
- catalog and policy API;
- routing/search and evidence workers;
- operator review UI.

The catalog and accepted context graph belong in a transactional database.
Large raw data belongs in the warehouse/object store. Turbopuffer stores corpus
search projections, routing projections, and bounded evidence ledgers. Queues
coordinate long-running snapshot and extraction jobs.

This separation allows an organization to replace its loader, warehouse,
vector service, or modeling tool without changing the meaning of accepted
context.
