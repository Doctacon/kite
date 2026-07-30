# Kite contribution boundary

Kite owns cross-source catalog, routing, evidence, context, governance, and
operator workflows.

Buoy owns acquisition, deterministic chunking, compact plan/apply, local
applied state, and search within one explicit namespace.

Keep provider code behind protocols. Unit tests must not require credentials or
network access. Provider mutation, legacy namespace cleanup, and production
model publication require separately approved work.

Use `codex/*` branches for implementation. Open draft pull requests and do not
self-merge.
