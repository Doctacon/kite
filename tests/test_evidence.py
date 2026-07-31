from __future__ import annotations

import unittest

from kite_context.evidence import EvidenceRef, EvidenceSnapshot
from kite_context.models import ContractError


class EvidenceTests(unittest.TestCase):
    def test_snapshot_identity_is_order_independent_and_deduplicated(self) -> None:
        first = EvidenceRef(
            connection_id="primary-turbopuffer",
            region="gcp-us-central1",
            namespace="crm-v1",
            row_id="account-1",
            apply_id="apply-a",
            artifact_hash="a" * 64,
            content_hash="b" * 64,
            source_uri="postgres://crm/accounts",
        )
        second = EvidenceRef(
            connection_id="primary-turbopuffer",
            region="gcp-us-central1",
            namespace="billing-v1",
            row_id="invoice-9",
            apply_id="apply-b",
            artifact_hash="c" * 64,
            content_hash="d" * 64,
            source_uri="snowflake://billing/invoices",
        )

        left = EvidenceSnapshot.create([first, second, first])
        right = EvidenceSnapshot.create([second, first])

        self.assertEqual(left.snapshot_id, right.snapshot_id)
        self.assertEqual(left.evidence, (first, second))

        with self.assertRaisesRegex(ContractError, "credentials"):
            EvidenceRef(
                row_id="unsafe",
                content_hash="e" * 64,
                source_uri=(
                    "https://user:password@example.com/source?accessToken=secret"
                ),
            )


if __name__ == "__main__":
    unittest.main()
