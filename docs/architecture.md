# Architecture

This document separates the target architecture from the provider-free slice
that is implemented today. Kite now has executable local catalog, evidence,
governance, workbench, and export behavior; live providers and production
governance remain outside the boundary.

## Implementation status

| Status | Capability |
| --- | --- |
| Implemented locally | Provider-neutral source/assets/versions and projection-target identities; SQLite catalog with Buoy schema-v1 attempts, receipts, independent verification outcomes, and scoped activation history; direct-plus-projected rank fusion; direct or projected evidence envelopes; one-component-per-proposal Data Vault review; Databox-local declared policy gate; portable accepted-subset export with a separate review ledger; loopback workbench; bounded Databox rehearsal |
| Contract or interface only | Authorization port, publication port, future live Buoy execution/search boundary, generic evidence-envelope and retrieval-selection shapes |
| Architectural proposal | Organization-wide discovery, live cross-source workers, policy service, model-assisted proposal generation, multi-user governance, analytics/semantic/Data Vault adapters |
| Not yet designed | Enterprise identity and quorum model, universal source/change contracts, a source-specific durable evidence-adapter/resolver framework beyond the Databox assembly, complete ontology merge semantics, longitudinal profiling protocol, standalone durable all-rejected review ledger, context-release selection/rollback, production deployment topology and SLOs |

## The boundary

Kite is the context and governance layer, not the universal ingestion engine.
The durable system of record and the search/evidence plane solve different
problems:

```mermaid
flowchart LR
    A["Operational and external sources"] --> B["Acquisition and normalization (dlt, Scrapling, connectors)"]
    B --> C["Durable raw, warehouse, or object storage"]
    C --> D["Kite source catalog and version identity"]
    C --> E["Direct evidence adapters (SQL, files, objects)"]
    C --> F["Buoy: one explicit source to one rebuildable projection"]
    F --> G["Turbopuffer namespace"]
    F -->|"schema-v1 receipt"| D
    D --> H["Compatibility, routing, and context build"]
    G --> H
    E --> H
    H --> I["Content-addressed evidence"]
    I --> J["Atomic taxonomy, ontology, key, and DV proposals"]
    J --> K["Human review and policy"]
    K --> L["Governed context release"]
    L --> M["Export adapters for analytics, semantic, or Data Vault layers"]
    M -. "separately approved implementation" .-> C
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
for web acquisition. Neither becomes Kite's catalog. Kite records the bounded
asset, its authority and disposition, and an honest source-version boundary.

Kite does not require every source version to be indexed. A governed build may
select evidence directly from a warehouse snapshot or durable object through a
read-only adapter, or it may select through a verified Buoy projection. Both
paths end in the same content-addressed evidence contract.

### Buoy indexing plane

Buoy receives one explicit source boundary and produces one reviewed,
rebuildable Turbopuffer index. Its apply receipt is the integration event. The
receipt binds source identity, namespace, region, plan/apply identities,
artifact hash, embedding contract, ranking contract, and write counts.

Buoy may perform the bounded reads and deterministic chunking needed to build
that one projection. That is distinct from enterprise acquisition and durable
history: dlt, Scrapling, and source-specific loaders remain responsible for
capturing and preserving systems-of-record data.

Kite never reaches into Buoy's private plan representation. It consumes a
versioned receipt and calls a future public single-index search/snapshot API.

### Kite control plane

Kite's local SQLite catalog keeps source identity and append-only receipt,
attempt, projection-generation, projection-version, independent verification,
and scoped series activation history per non-secret provider connection,
region, and namespace. One generation binds one exact source version and
target. Schema-v1 receipt
registration revalidates the preserved raw apply evidence and binds its plan,
artifact, target, explicit source, source kind, and site identity to the
attempt and spec. Every vector projection spec explicitly declares whether it
is fixture-only plus its exact expected artifact, embedding model, precision,
dimensions, and ranking contract; the receipt must match those values.
An immutable live version starts as `applied_unverified`; a separate terminal
verification outcome is required for production activation. Independently
rejected versions may be marked `quarantined`. Simulated fixture projections
can activate only in local-evaluation scope and are blocked from independent
verification and production activation. Production and local-evaluation
activation pointers are separate. Source-version predecessor observations,
spec creation, attempt events, receipts, projection versions, verification
outcomes, and activations must have causally nondecreasing timestamps. A
populated development schema-v1 projection lifecycle is not
silently upgraded to the scoped verification model: opening it fails closed
and requires a local catalog rebuild. Migration also rejects a schema-v1 file
whose required primary-key, nullability, uniqueness, or foreign-key structure
does not match the known development schema. The earlier corpus-card catalog still adds
organization-owned descriptions, aliases, and tags for routing. Policy,
stewardship, and visibility enforcement are not yet implemented. Any live
router must call a deny-by-default authorization adapter before relevance
work; the repository defines that port but does not implement an identity
provider. Routing applies hard
connection/region/embedding compatibility gates and combines lexical and
semantic relevance. Federated search preserves the full provider connection,
region, and namespace in every projected evidence identity and fuses local
ranks instead of comparing unrelated raw scores. Direct durable-source
evidence retains its source-version identity without inventing provider
coordinates.

The first reserved Kite namespace is
`kite-source-index-catalog-v1`. Legacy `buoy-routing-catalog-v1` data is
read-only migration input, never silently reinterpreted.

### Evidence and context plane

The local context build freezes exact source versions, evidence resolver
strings and hashes, and separate retrieval-selection provenance. The generic
envelope validates shape and content identity but does not dereference
arbitrary locators. Catalog metadata, raw receipt extensions, and evidence
locators reject embedded userinfo and credential-like URI parameters. The
Databox assembly separately verifies its sanitized
files and SQLite relation, and export verifies each embedded
`kite-content://` payload against its hash. When a
projection selected a row, the envelope additionally requires its complete
projection, apply, artifact, connection, region, and namespace proof. A direct
warehouse/file evidence envelope leaves the entire projection proof absent;
partial projection identity is invalid.

The implemented proposal and review layer uses a versioned structured claim
schema and supports:

- concepts with definitions and source-field mappings;
- directional relationships with endpoints and cardinality;
- taxonomy alignments with explicit match rules;
- candidate business keys with expression, normalization, and scope; and
- Data Vault mapping guidance with named Hub, Link, and Satellite components.

Every proposal is versioned and can be traced to its context build. Supporting
and contradicting evidence are separate. Concepts, relationships, taxonomy,
business keys, and Data Vault mappings receive independent immutable decisions.
Each Data Vault proposal contains exactly one Hub, Link, or Satellite
component, so acceptance and rejection remain component-level. Models may
eventually propose; people govern. Rejected, needs-changes, and pending items
remain visible in session and are included in the separate review ledger
whenever an accepted-subset export exists. Durable standalone export for an
all-rejected session is not implemented.

### Publication plane

Today, accepted context can only become a local, content-addressed JSON export.
An export is invalid without a complete catalog closure: every evidence
envelope closes through its exact source system, asset, and version, while
projected evidence additionally closes over its spec, succeeded attempt, raw
receipt, projection version, any independent verification, and scoped
activation. Raw catalog and Databox policy/fixture provenance is recursively
screened for credential-like fields before inclusion. Before the Databox
interactive export, Kite reopens and compares the durable SQLite catalog with
the immutable session closure. Constructing and validating a
manifest in memory does not declare it exported. The interactive file-export
path publishes atomically without replacing an existing content-addressed
target, and advances UI state to `export_ready` only after a successful write.

Future adapters may translate an explicitly approved release into dbt metadata,
a warehouse catalog, semantic-model definitions, or Data Vault automation
inputs. Review acceptance never implies publication, and no discovery step may
mutate production tables.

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

## What the current experiment establishes

The Databox slice demonstrates that two meaningfully different source assets
can retain independent identity and provenance while contributing evidence to
one governed concept package. The eBird document is selected through a
simulated, locally scoped Buoy projection; the GBIF rows are persisted and
read from a SQLite relation by a bounded ordered scan, then ranked in process,
with no invented projection identity. It
also demonstrates the key governance case:
the reviewer can accept `Species` and its source relationships while requesting
changes to the scientific-name business key, which keeps dependent Hub guidance
out of the release.

It does not demonstrate complete company coverage, live provider verification,
business-key uniqueness or stability over time, ontology quality at scale,
multi-user governance, Data Vault code generation, or safe production
publication. It also does not demonstrate SQL predicate/ranking pushdown or
warehouse-scale direct retrieval. Those claims require longitudinal source
versions, structural profiling, policy and identity integration, and a
separately approved target adapter.

## Proposed deployment shape

Kite may eventually have four independently scalable services:

- connector/orchestration integration adapters;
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
