# Provider-free Databox pilot

The first governed-context rehearsal uses Databox as a read-only fixture donor.
It does not call eBird, GBIF, an embedding provider, Turbopuffer, or any other
external service.

## Source pair

- eBird recent observations become a bounded document materialization selected
  through one simulated, local-only Buoy projection.
- GBIF occurrences become a durable SQLite relation with stable `document_id`,
  `title`, `content`, source locator, and per-row content hash. Kite performs a
  bounded ordered SQL scan and ranks the returned documents in process; it
  does not invent a Buoy or Turbopuffer identity for the relation.

The pair gives Kite independent provider identities, different record keys and
grains, and a plausible shared Species concept. The checked-in Databox captures
are inputs only; Kite does not copy them into this repository.

## Input boundary

The operator supplies a Databox checkout or explicit capture paths. The pilot
records:

- the declared Databox revision, whether a real Git checkout verified it as
  `HEAD`, and whether tracked files were dirty at preparation time;
- every selected input path and SHA-256 hash;
- provider/source identity and canonical public endpoint (the raw request
  remains covered by the caller-owned input hash rather than copied);
- a separately content-addressed license/privacy review decision, reviewer, and
  timestamp;
- materialization and canonicalization version;
- deterministic logical content hashes.

Private eBird locations and submissions remain ineligible even when a capture
claims to be sanitized. The pilot excludes every record explicitly marked as a
private location, records the exclusion count, and removes location coordinates
and submission IDs from the semantic document representation. GBIF record-level
license values are retained in the manifest and generated document metadata.
The privacy filter runs on both observation and taxonomy inputs, including when
the same capture is intentionally reused to derive bounded taxon labels.

Pending policy status or an `UNVERIFIED` declaration blocks routing, projection
activation, context review, and export. Changing only the policy decision does
not change the fixture or source-version identity.

The generated artifacts live in a caller-selected temporary or ignored output
directory. They are not repository fixtures and are not production data.

The provider-free command writes:

- `manifest.json`, with checkout/input hashes, declared review state, limits,
  and derivative hashes;
- `ebird_document.json`, the bounded document representation;
- `gbif_documents.jsonl`, the bounded document-shaped relation rows;
- `gbif_documents.sqlite3`, the verified durable relation used by SQL-backed
  retrieval;
- `kite_catalog.sqlite3`, the local source/projection catalog and activation
  history; and
- `pilot-summary.json`, an operator-readable preparation summary.

No context export is created during preparation. The workbench release control
creates a content-addressed `kiteexport_*.json` file only after at least one
claim has been accepted. That export includes a separate review ledger for
pending, rejected, and needs-changes items in the same build, plus the complete
projection attempt/receipt/version/verification/activation chain. Export file
publication is atomic and idempotent; no existing target is overwritten.

Preparation expects a fresh output directory and writes its artifacts in
sequence. It is intentionally non-resumable: a later preparation failure may
leave partial local output, which the operator should inspect and replace with
a new output directory for retry. This is not a production job-recovery
protocol.

When the caller additionally supplies a local DuckDB Python runtime,
`--materialize-duckdb` creates an optional comparison artifact. It is not the
relation used by the central experiment. The physical SQLite or DuckDB file is
not used as source content identity; the pilot records a canonical logical row
hash and verifies persisted SQLite rows in stable document-ID order. Existing
database files are never overwritten.

## Blinded evaluation

Databox's modeled taxonomy, ontology, conformed SQL, data dictionary, and
cross-source-species decisions are excluded from proposal inputs. Preparation
accepts only role-labeled eBird or GBIF JSON/VCR captures inside the supplied
checkout and rejects paths containing known model, transform, ontology,
dictionary, semantic, or oracle markers. The selected role-to-path mapping and
input hashes are frozen in the manifest. After review is frozen, excluded
artifacts can be compared as a human-authored oracle.

This boundary prevents accidental use of the known Databox answer set; it
cannot cryptographically prove that an arbitrary capture's author had no prior
knowledge. A stronger future evaluation would have an independent operator
select and seal the capture inputs before Kite's proposal run.

The expected review package separates:

1. a shared Species concept;
2. eBird Observation and GBIF Occurrence concepts;
3. the two directional Species relationships;
4. a normalized-scientific-name business-key proposal;
5. one taxonomy alignment for each shared normalized scientific name present;
6. five single-component Data Vault proposals: one Hub dependent on the key,
   two Links dependent on their relationship proposals, and two Satellites
   dependent on their source concepts.

The reviewer can accept the concept while requesting changes to or rejecting
the key. Any dependent Hub recommendation stays blocked.

## Run it

From the Kite checkout:

```bash
.venv/bin/kite databox-pilot \
  --checkout /path/to/databox \
  --ebird-observations packages/databox-sources/tests/ebird/cassettes/test_resources/test_recent_observations_returns_rows.yaml \
  --ebird-taxonomy packages/databox-sources/tests/ebird/cassettes/test_resources/test_recent_observations_returns_rows.yaml \
  --gbif-occurrences packages/databox-sources/tests/gbif/cassettes/test_resources/test_occurrences_resource_fetches_public_search_endpoint.yaml \
  --checkout-revision COMMIT_SHA \
  --source-observed-at 2026-07-31T12:00:00Z \
  --privacy-review-status approved_for_local_test \
  --license-review-status approved_for_local_test \
  --ebird-license "Reviewed caller-owned eBird capture; local evaluation only" \
  --gbif-license "Reviewed record-level licenses in the bounded GBIF capture" \
  --policy-reviewed-at 2026-07-31T12:30:00Z \
  --output /tmp/kite-databox-pilot \
  --serve
```

The server binds only to loopback and prints its local URL. Every proposal
starts pending. The UI shows the structured claim, readable evidence excerpts,
source/version identity, “read directly from source” versus “search
projection” retrieval mode, and supporting
versus contradicting evidence. It visualizes dependency status and exact pinned
revisions, requires a rationale, and prevents acceptance when a dependency is
unresolved. Decisions are immutable for that proposal revision.

The workbench and context repository are currently in memory. Stop it with
Ctrl-C. The SQLite catalog, sanitized artifacts, summary, and any explicit
export remain on disk, but an unfinished review session cannot yet be resumed.

Add `--materialize-duckdb` only when the invoking Python environment supplies
DuckDB. The pilot then creates `gbif_documents.duckdb`, verifies its ordered
logical rows, and reports the content hash; DuckDB is intentionally not a Kite
runtime dependency. The command checks for that optional runtime before writing
the core pilot artifacts.

## Provider-free and live stages

The provider-free rehearsal uses one fixture projection receipt plus one
SQL-backed bounded relation adapter and fuses their deterministic local ranks.
The relation adapter scans the bounded fixture in document-ID order and ranks
in process; it does not prove predicate or ranking pushdown. The projection is
labeled simulated, can activate only in local-evaluation scope, and is never
production eligible. Proposal generation consumes only the rows selected by
that federated retrieval.

A later live stage requires separate approval for exact namespaces, region,
provider connection, model, writes, stale-row policy, costs, and rollback. The
live stage is outside the active vertical-slice specification.

## What this proves—and does not

The rehearsal proves that Kite can account for two independent assets, preserve
their version and optional-projection provenance, federate a projected document
with a SQL-backed bounded database relation, propose a shared structured concept
without collapsing source grains, govern each claim separately, and exclude
unresolved structural guidance from a portable local release.

It does not prove exhaustive source discovery, live Buoy compatibility,
scientific-name uniqueness or temporal stability, enterprise ontology quality,
multi-reviewer policy, executable Raw Vault design, or production publication.
It also does not prove warehouse-scale retrieval or SQL ranking pushdown.
