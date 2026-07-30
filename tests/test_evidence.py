from __future__ import annotations

import unittest

from kite_context.evidence import EvidenceRef, EvidenceSnapshot


class EvidenceTests(unittest.TestCase):
    def test_snapshot_identity_is_order_independent_and_deduplicated(self) -> None:
        first = EvidenceRef(
            "primary-turbopuffer",
            "gcp-us-central1",
            "crm-v1",
            "account-1",
            "apply-a",
            "a" * 64,
            "b" * 64,
            "postgres://crm/accounts",
        )
        second = EvidenceRef(
            "primary-turbopuffer",
            "gcp-us-central1",
            "billing-v1",
            "invoice-9",
            "apply-b",
            "c" * 64,
            "d" * 64,
            "snowflake://billing/invoices",
        )

        left = EvidenceSnapshot.create([first, second, first])
        right = EvidenceSnapshot.create([second, first])

        self.assertEqual(left.snapshot_id, right.snapshot_id)
        self.assertEqual(left.evidence, (second, first))


if __name__ == "__main__":
    unittest.main()
