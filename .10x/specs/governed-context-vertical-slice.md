Status: active
Created: 2026-07-31
Updated: 2026-07-31

# Governed Context Vertical Slice

## Objective

Prove, without provider calls, that Kite can account for two independent source
assets, preserve their versions and any optional projection receipt, federate
direct and projected retrieval, select verifiable
cross-source evidence, generate atomic context proposals, capture mixed human
review outcomes, and export one immutable governed context release.

## Required lifecycle

```text
SourceSystem
  -> SourceAsset
  -> SourceVersion
     -> optional ProjectionSeries / Generation / Attempt / Receipt / Version
        -> local or verified ProjectionActivation
  -> EvidenceEnvelope / ContextBuild
  -> ProposalRevision
  -> ReviewDecision
  -> GovernedRevision
  -> ContextRelease
```

## Catalog requirements

1. Core identities are provider-neutral and secret-free.
2. Source systems and bounded assets are separate records.
3. Every asset has an explicit coverage disposition.
4. Every version has a durable locator, manifest identity, observation time,
   acquisition provenance, and reproducibility grade.
5. Projection receipts are append-only and activation is separate.
6. Projection lifecycle transitions fail closed.
7. Local persistence uses transactions and preserves idempotency.
8. One projection generation binds one exact source version and target; the
   stable series owns activation and cross-generation rollback.
9. Raw schema-v1 receipt evidence must validate and match the attempt's exact
   plan, artifact, target, explicit source, source kind, and site before
   persistence. Every vector projection spec must declare an explicit boolean
   fixture-only mode plus exact expected artifact, embedding, and ranking
   contracts, and the receipt must match them.
10. A real projection version starts `applied_unverified`; one separate
    terminal verification outcome is `verified` or `quarantined`. Production
    activation requires `verified`. Fixture-only specs require
    `simulated_fixture`, cannot receive independent verification, and can
    activate only in local-evaluation scope.
11. Production and local-evaluation activation pointers are independent.
12. Source-version predecessor observations, projection-spec creation, attempt
    events, receipts, projection versions, verification outcomes, and
    activations have causally nondecreasing timestamps.
13. A populated development schema-v1 projection lifecycle fails closed on a
    schema-v2 open and requires a local rebuild; migration never reinterprets
    its verification or activation state. Promotion also requires the known
    primary-key, nullability, uniqueness, and foreign-key fingerprint.
14. Catalog, receipt-extension, and evidence locators are absolute and reject
    embedded userinfo or credential-like query/fragment parameters, including
    camel-case spellings.

## Evidence and governance requirements

1. An evidence envelope binds exact source, source version, content hash,
   durable resolver, media type, canonicalization version, policy version, and
   any exact projection/apply identity used to select it. Direct durable-source
   evidence is valid without a projection; partial projection identity is not.
2. Retrieval query and rank are selection provenance, not evidence identity.
3. Context builds are deterministic, order-independent closed sets of evidence
   plus selection provenance. Generic locator dereferencing is outside this
   slice; the Databox assembly verifies its bounded files/relation and export
   verifies embedded evidence bytes.
4. Each proposal revision is one claim and separates supporting from
   contradicting evidence.
5. Review decisions are immutable, revision-specific, and independently
   applicable to concepts, keys, relationships, taxonomy, and Data Vault
   mappings.
6. Releases include only accepted governed revisions whose dependencies are
   satisfied.
7. Export closes released revisions over their exact proposal, decision,
   reviewer rationale, context build, evidence, and selection provenance.
8. Export is local and cannot mutate production systems.
9. Databox privacy/license approval is a separate immutable policy decision;
   pending or unverified policy blocks routing, review, activation, and export.
10. Multi-source fixture provenance links to each source version separately;
    changing one source must not redefine an unchanged peer source version.
11. Exported projected evidence is closed over its exact spec, succeeded
    attempt, raw receipt, version, optional verification, and scoped activation.
12. Export publication is atomic and idempotent, refuses divergent existing
    content, and advances workbench state only after a successful write.
13. Export requires complete catalog provenance for every evidence source,
    even when no projection was used. Raw catalog, fixture, and policy records
    reject credential-like fields and secret-bearing locators before export.

## Operator workbench

The local provider-free workbench exposes:

- inventory and coverage;
- source versions and projection health;
- context-build evidence selection;
- an atomic review queue with Accept, Needs changes, and Reject controls;
- immutable release manifests and validation status.

The queue requires a decision rationale, shows supporting and contradicting
evidence separately, exposes dependency status, and prevents acceptance while a
dependency is unresolved. An accepted concept does not make its business key
or implementation mapping accepted.

It must remain useful without an identity provider, external model, database
server, or Turbopuffer credentials, and it must clearly label that operating
mode as local evaluation rather than production governance.

## Databox rehearsal

The primary source pair is a bounded sanitized eBird document materialization
selected through a simulated Buoy projection and a GBIF document-shaped SQLite
relation queried directly. A caller supplies the Databox
checkout; Kite does not copy or redistribute the upstream cassettes.

The rehearsal records:

- declared Databox revision, Git-HEAD verification result, tracked-dirty state,
  and authoritative selected-input hashes;
- source and durable-materialization identities;
- privacy and license review status;
- deterministic logical row/content hashes;
- one fixture-only projection receipt, one SQL-backed bounded relation result
  set (ordered scan plus in-process ranking), and their federated ranks;
- proposal and decision provenance.

Databox's modeled taxonomy, ontology, conformed SQL, and context decisions are
excluded from proposal inputs and may be used only as a blinded evaluation
oracle after the review is frozen. Preparation must record input roles and
reject known model, transform, ontology, semantic, dictionary, and oracle paths.
This is an accidental-contamination control, not cryptographic proof that an
arbitrary capture was authored without prior knowledge.

The expected proposal package contains a shared `Species` concept, separate
Observation and Occurrence concepts, two independently reviewable
relationships, one taxonomy alignment per shared normalized scientific name,
a separately reviewable scientific-name business-key proposal, and five
single-component Data Vault proposals: one Hub, two Links, and two Satellites
with their exact key, relationship, or concept dependencies.

## Failure and rollback

- Invalid or incompatible receipts never activate; a simulated receipt can
  activate only in local-evaluation scope.
- Missing or mismatched Databox artifact/relation bytes prevent context export.
  A generic durable-resolver registry has not been designed.
- Interrupted or unresolved attempts remain non-activatable. An independently
  rejected, already-recorded projection version may receive a terminal
  `quarantined` verification outcome. Unknown/partially applied provider-target
  reconciliation and recovery are not implemented.
- Rejected, needs-changes, and pending proposals remain visible in session and
  are retained in the review ledger alongside any accepted-subset export. A
  standalone durable all-rejected review ledger is not implemented.
- A release with missing or rejected dependencies fails.
- Projection rollback restores a previously active generation within the same
  activation scope and never deletes provider data. Context-release selection
  and rollback have not been designed.
- Preparation uses a fresh output directory and is non-resumable; a failed run
  may leave partial local artifacts for operator inspection.

## Acceptance criteria

- All unit and integration tests are provider-free and credential-free.
- The provider-free catalog survives a process boundary in local SQLite; the
  current context-review session is explicitly in-memory and non-resumable.
- Identical inputs produce identical content-addressed identifiers.
- Policy decisions do not change source-content identities.
- Every released governed revision resolves to exact evidence and source
  versions.
- Concept, key, relationship, and Data Vault decisions can differ.
- An unaccepted key blocks dependent Hub guidance.
- The Databox rehearsal uses at least two independent source identities, truly
  queries one durable database relation, and records both supporting and
  ambiguous evidence when the supplied fixture contains it.
- No upstream fixture payload, credential, or private location is committed to
  Kite.
- No provider, legacy namespace, release service, or production target is
  mutated.
