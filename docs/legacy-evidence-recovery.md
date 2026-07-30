# Legacy evidence recovery boundary

Buoy's final evidence-snapshot experiment did not reach a complete,
provider-verified snapshot. An unmerged Buoy commit (`61f4d84`) records the
local evidence from an attempt that wrote 1,000 ledger rows before stopping.

The Buoy/Kite split performs no Turbopuffer deletion, repair, rename, or
additional write. In particular:

- `buoy-evidence-*` namespaces remain external legacy state;
- `buoy-routing-catalog-v1` remains a legacy control-plane namespace;
- Kite's new `kite-*` identifiers do not claim those resources;
- incomplete resources are ineligible for routing or accepted context;
- local logs and provider inventory must be reconciled before any cleanup.

A future recovery run needs an explicit operator-approved inventory:

1. list exact legacy resource IDs in the correct region;
2. compare them with the recorded local attempt and applied-index identities;
3. classify each resource as complete, incomplete, unrelated, or ambiguous;
4. export any evidence needed for audit;
5. propose exact-ID repair or deletion operations for separate approval.

Prefix deletion, inferred ownership, and automatic migration are forbidden.
