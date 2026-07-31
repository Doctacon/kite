Status: active
Created: 2026-07-31
Updated: 2026-07-31

# Context Is Governed Through Atomic Versioned Claims

## Decision

Kite represents generated taxonomy, ontology, source mappings, business keys,
and Data Vault guidance as immutable proposal revisions. A proposal revision
is one atomic claim and binds:

- an immutable context build containing closed evidence and selection
  provenance;
- supporting and contradicting evidence;
- generator, model, prompt, template, or rule identity as applicable;
- assumptions and known conflicts;
- confidence components;
- required validation.

The governed payload is structured, not prose-only. Concept claims name their
definition and source mappings; relationships name their endpoints and
cardinality; taxonomy alignments name both values and match rule; business keys
name their expression, normalization, and scope; each Data Vault mapping names
exactly one candidate Hub, Link, or Satellite and its dependency.

Concept, alias, relationship, taxonomy, business-key, and Data Vault mapping
claims are reviewed independently. Accepting a shared business concept never
accepts its proposed business key, relationship, cardinality, or Data Vault
mapping by implication.

Review outcomes are `accept`, `reject`, or `request_changes`. Every decision
targets one exact proposal revision, and each revision can receive only one
immutable decision. A reversal requires a new proposal revision and a new
decision. Acceptance of that revision creates a governed revision that
supersedes the prior governed revision; rejection never removes the proposal,
decision, or evidence.

An accepted proposal creates an immutable governed revision under a stable
governed-object identity. A context release is a content-addressed manifest of
exact governed revisions. Consumers use a release, not a mutable collection of
"latest" records.

When an accepted-subset release exists, its portable export includes a separate
review ledger for every proposal and decision in the released build, including
pending, rejected, and request-changes outcomes. Resumable review storage and a
standalone durable ledger for an all-rejected session remain future work.

## Publication boundary

The initial publication mechanism is export-only. It may produce an accepted
context manifest, provenance report, validation report, and proposed semantic
or Data Vault mapping. Review acceptance does not authorize publication, and
publication does not authorize production mutation.

Any future production publisher requires an explicit target, dry-run or diff,
validation result, operator approval, idempotency key, rollback plan, and
receipt.

## Consequences

Vector similarity, clustering, and language models can rank or generate
proposals but cannot create governed context. Business-key and Data Vault
recommendations additionally require structural profiling, temporal stability,
source reconciliation, and steward judgment.

The first operator workbench uses item-level review with package context. It is
a local single-operator surface until an identity and policy adapter is
implemented. Multi-party quorum, delegation, and separation of duties remain
future decisions.
