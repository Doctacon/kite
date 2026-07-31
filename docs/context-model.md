# Governed context model

Kite accounts for durable business data without requiring every source to use
one storage or retrieval technology. A warehouse relation, object snapshot,
document corpus, and Buoy namespace can all contribute evidence while keeping
their original identity and authority.

## Identity chain

```text
SourceSystem
  -> SourceAsset
  -> SourceVersion
  -> ProjectionVersion (optional)
  -> EvidenceEnvelope
  -> ContextBuild (closed evidence plus selection provenance)
  -> ProposalRevision
  -> ReviewDecision
  -> GovernedRevision
  -> ContextRelease
```

### Source systems and assets

A source system is an origin or administrative boundary. A source asset is one
bounded object within that system: a relation, API resource, document corpus,
bucket prefix, stream, or comparable unit.

An asset is accounted for when it has an explicit coverage disposition and
rationale. Accounted assets do not have to be indexed. This distinction lets
Kite report gaps and intentional exclusions without turning Turbopuffer into
the enterprise catalog.

### Source versions

A source version is an immutable or honestly classified observation of an
asset. It binds a durable locator, schema or content manifest, acquisition run,
observation time, and reproducibility grade:

- `immutable`: the exact bytes or transactionally consistent snapshot are
  retained;
- `rebuildable`: the inputs and boundary are sufficient to reproduce the
  version;
- `observed`: Kite can prove what it inspected but cannot reproduce an exact
  historical state.

Source-kind adapters define valid version boundaries. For example, document
corpora use sorted object-version/hash manifests, while database relations need
a snapshot, transaction boundary, CDC watermark, or an explicit `observed`
classification.

### Projections

A projection is an optional derived representation of exactly one source
version. A stable projection series contains immutable generations; each
generation binds one source version, target, and configuration. For Buoy, Kite
records the requested generation, attempts, complete raw schema-v1 apply
receipt, normalized receipt view, immutable projection version, optional
independent verification outcome, and scoped series-level activation events.

The full physical target is the non-secret provider connection, region, and
namespace. Kite assigns that target explicitly. Receipt registration rechecks
the successful approved apply proof and exact plan, artifact, target, source,
source-kind, and site bindings. Every vector spec has an explicit fixture-only
boolean and exact expected artifact, embedding, and ranking contracts; those
values must match the receipt. It never activates a projection implicitly. A real immutable
version starts `applied_unverified`; a separate terminal
`ProjectionVerification` outcome is either `verified` or `quarantined`.
Production activation requires the verified event. A `simulated_fixture`
version has no fabricated verification and is limited to local evaluation.
Production and local-evaluation pointers are independent. Rollback changes the
pointer only within the selected scope, without deleting remote state, and may
cross generations. Context-release pointer selection and rollback have not
been designed. Source-version, spec, attempt, receipt, projection-version,
verification, and activation timestamps are causal and nondecreasing. Kite
refuses to reinterpret a populated development schema-v1 projection lifecycle
as schema-v2 verification/scope state; those local catalogs require a rebuild.
Schema promotion also requires the known primary-key, nullability, uniqueness,
and foreign-key fingerprint rather than trusting table names alone.

## Evidence

An evidence envelope identifies one canonical source fragment. Its identity is
independent of the query that found it. It records the source version, durable
resolver, canonical content hash and media type, policy version, and row
identity. A directly selected warehouse/file fragment needs no search
projection. If Buoy/Turbopuffer was used, projection version, connection,
region, namespace, apply ID, and artifact hash are required together; a partial
projection proof is rejected.

A retrieval or selection event separately records query, route, rank, and
reason for inclusion. A deterministic context build freezes a closed set of
envelopes and selections for proposal generation. Generic envelope validation
does not dereference an arbitrary resolver. The Databox assembly verifies its
bounded files and SQLite relation, and portable export verifies embedded
content bytes.

A content hash without retained bytes or a durable resolver is an integrity
claim, not durable evidence.

## Proposals and review

One proposal revision contains one schema-v1 structured claim. Supported claim
types are:

- concept with stable ID, definition, and source mappings;
- alias with concept, scope, and source mappings;
- directional relationship with endpoint IDs and cardinality;
- taxonomy alignment with source/target values and match rule;
- business key with concept, expression, normalization, and scope;
- Data Vault mapping with exactly one named candidate Hub, Link, or Satellite
  component per proposal.

Each revision records supporting and contradicting evidence, generator
identity, assumptions, confidence components, source coverage, and validation
requirements. Semantic similarity can support a proposal but cannot prove key
stability, uniqueness, referential integrity, or temporal behavior.

Review outcomes are Accept, Reject, and Request changes. A decision targets an
exact immutable proposal revision. Accepted concepts do not transitively accept
their keys, relationships, or Data Vault mappings. Each proposal revision can
receive only one immutable decision. Reversal requires a new proposal revision
and a new decision; when that revision is accepted, its governed revision
supersedes the prior governed revision without altering history.

The local workbench records a rationale, reviewer, timestamp, and exact
decision ID with each decision; shows dependency status and pinned proposal
revisions beside the dependent claim; and disables acceptance while a
dependency is unresolved. It displays the typed claim, source/version,
retrieval mode, content hash, and readable excerpts for supporting and
contradicting evidence separately.
The workbench is currently a single-process session; its source/projection
catalog persists in SQLite, while proposal decision durability beyond the
session comes from an explicitly written export manifest. Constructing the
same manifest in memory leaves the workbench `ready_for_local_export`; only a
successful atomic file write marks it `export_ready`. Resumable context review
storage is not implemented yet. When at least one accepted governed
revision exists, the export carries a separate review ledger containing all
proposal revisions from the released build, all decisions, and pending IDs.
An all-rejected or all-needs-changes session cannot yet produce a standalone
durable ledger and is lost when the process stops.

## Governed revisions and releases

An accepted proposal creates a governed revision under a stable governed-object
identity. A context release is a content-addressed manifest of exact governed
revisions whose dependencies are satisfied.

The initial release target is a portable export-only manifest. Catalog
provenance is mandatory, even for direct-only evidence. It closes each
released governed revision over the exact proposal, decision (including
reviewer and rationale), context build, evidence envelopes, and selection
provenance needed to verify it after the in-memory session ends. For the
Databox pilot it also embeds the source/input manifest and the separately
content-addressed privacy/license review. Content-addressed fixture-source
links associate that batch manifest with each independently identified source
version, so a change in one source does not redefine an unchanged peer. Its
catalog provenance closes every envelope through its exact source system,
asset, and version, and closes each projected envelope over the exact
projection spec, succeeded attempt, raw receipt, immutable version, optional
verification, and scoped activation. Catalog, fixture, and policy records are
rejected if their fields or locators imply embedded credentials. Any
production semantic or Data Vault publisher remains a separate approved
operation.
