Status: recorded
Created: 2026-07-30
Updated: 2026-07-30
Target: codex/bootstrap-kite diff from 101e46cfd70bc21cd5f46aef4d863b29f7ee6cc5
Verdict: pass

# Kite Bootstrap Review

## Scope

Independent reviews inspected the provider-neutral receipt, catalog, routing,
federated fusion, evidence, ports, CLI, documentation, tests, and built
archives. Reviewers made no repository edits.

## Findings and disposition

Iterative review found that the first draft needed stricter fail-closed
contracts. Repairs:

1. aligned `snapshot-id` CLI input with the complete content-addressed evidence
   reference;
2. made vector dimensions mandatory for routing compatibility;
3. required the exact Buoy source-kind projection, credential-free URI,
   source-specific attributes, canonical hashes, and artifact identity;
4. separated append-only receipt registration from editable card activation;
5. canonicalized evidence hashes as 64 lowercase hexadecimal characters;
6. rejected non-finite routing scores and duplicate eligible namespaces;
7. made federated RRF reject invalid `rrf_k`, repeated namespace groups,
   namespace mismatches, and duplicate namespace-qualified row identities.

The final independent RRF acceptance passed all three new negative cases,
passed the focused tests 2/2, inspected the final wheel for the repaired guards
and Apache LICENSE, and observed a clean diff check.

## Verification

Parent-observed closure validation passed 15 tests on Python 3.11 and 15 on
Python 3.13, lock validation, wheel/sdist build and inventory, clean
installed-wheel imports/help/version, installed-wheel invalid-RRF rejection,
and `git diff --check`.

## Verdict

**Pass.** The bootstrap satisfies the active initial context contracts without
provider mutation. Remaining live adapters, durable services, identity/policy
integration, extraction/model work, UI, and publication behavior are explicit
future work and require their own decisions and tests.
