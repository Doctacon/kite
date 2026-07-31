Status: recorded
Created: 2026-07-31
Updated: 2026-07-31
Relates-To: .10x/tickets/done/2026-07-31-governed-context-vertical-slice.md, .10x/specs/governed-context-vertical-slice.md

# Governed Context Vertical Slice

## Authoritative checkouts

Implementation started from Kite `main` and `origin/main` at
`492bd180c283f1eedda05a9ce74aebb28b2de829` on
`codex/governed-context-vertical-slice`. The read-only references were clean,
checked-out `main` branches matching their tracking refs:

- Buoy: `c7a47a8565f578b9efcef9d23e072c05c98848d8`;
- Databox: `3a6b99aeba1c3624d9318979ad66b88bf3f5c4c3`.

No old task branch was treated as authoritative.

## Implemented closure

The approved work packages now provide:

- provider-neutral source-system, asset, version, coverage, and optional
  projection identities;
- a transactional SQLite catalog with versioned schema migration, immutable
  source history, Buoy plan/apply attempts, preserved schema-v1 receipts,
  independent verification, scoped activation, rollback history, and a
  read-only semantic integrity audit;
- strict exact-source, artifact, target, embedding, ranking, fixture, causal
  timestamp, secret-free locator, and receipt checks;
- content-addressed evidence envelopes, retrieval selections, context builds,
  atomic typed proposals, immutable decisions, governed revisions, releases,
  complete review ledgers, and export-only manifests;
- a loopback workbench that visualizes typed claims, direct versus projected
  evidence, contradictions, dependencies, Accept, Needs changes, Reject, and
  blocked downstream claims;
- a provider-free Databox assembly over a simulated Buoy projection of a
  sanitized eBird document and a directly queried SQLite GBIF relation; and
- complete source/catalog/evidence/policy closure on every export. Missing
  catalog provenance, forged identities, semantic lifecycle corruption,
  credential-like fields, or changed durable artifacts fail closed.

## Databox rehearsal

The final run used only caller-owned, tracked Databox VCR captures. Its Git
revision was verified and clean. It recorded:

- fixture:
  `databox_fixture_7e5c6234842e2fa3318b8d2566e8261a5423442300570eb31c1ebb8dce20e993`;
- context build:
  `kitebuild_b80e3712aaf84e7f6864236193081053af5459dd63caf3fd7f5c7f767ed24809`;
- two systems, assets, and source versions: one `document_corpus` and one
  `database_relation`;
- simulated namespace `file-md-databox-ebird-12e0c7e7e4027241-v1` with raw
  receipt `kitereceipt_23fa551e7e3a6db77a1aa263c815ec551c3734051b2e1b0d374bbb7d92e14384`;
- one direct SQL relation, one local-evaluation projection, no independent
  fixture verification, and no production activation;
- 12 atomic proposals: three concepts, two relationships, one taxonomy
  alignment, one business key, and five single-component Data Vault mappings;
- 12 decisions with both `accept` and `request_changes`; the six governed
  revisions were concepts, relationships, and taxonomy only; and
- release `kiterel_2ed4435e137d1ace5c2adab8367c2a263031ae9287eb9be2ffddfc329d3a2185`
  and export
  `kiteexport_2f784744ec000d1fd9076b2883eb09f24f1ed983c0614460c51a14bb8ecf5ada`.

The separately accepted Species concept did not accept the proposed scientific
name business key. Requesting changes to that key kept the Species Hub
proposal blocked. The exported accepted subset retained all 12 proposals and
decisions in its review ledger.

## Validation

All validation was local:

- unittest discovery: 101 tests passed;
- Python compilation and `git diff --check`: passed;
- `uv lock --check`: passed;
- wheel and source distribution: built successfully;
- archive inventory: all vertical-slice modules and Apache-2.0 license present;
  `.10x` records absent from distributions;
- clean installed-wheel smoke: imports, schema version 2 integrity audit,
  `kite --version`, and `kite databox-pilot --help` passed; and
- actual browser flow at 1280×720: 12 review cards, both retrieval modes,
  readable relationship endpoints, rationale-backed mixed decisions,
  dependency blocking, atomic local export, and no horizontal overflow passed.

Adversarial tests additionally cover malformed or concurrent migrations,
source-history cycles, broken relational parents, invalid attempt transitions,
stale-row receipt mismatch, forged verification/activation histories,
incomplete export closure, recomputed-ID forgeries, and direct, camel-case,
nested, or URI-carried credential material.

## Side-effect boundary

No Turbopuffer, Buoy provider, warehouse, object store, external model, or
production publication call was made. No remote namespace or legacy Buoy
evidence was listed, read, changed, migrated, or deleted. Databox and Buoy were
read-only. No GitHub/package release, commit, push, pull request, or merge was
performed.

## Limits

This experiment does not prove exhaustive company-wide source discovery,
longitudinal business-key stability, live Buoy execution or provider
verification, warehouse-scale predicate/ranking pushdown, ontology quality at
scale, durable resumable or multi-user review, enterprise identity/policy
integration, Data Vault DDL generation, context-release rollback, or safe
production publication.
