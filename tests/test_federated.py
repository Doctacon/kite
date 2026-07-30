from __future__ import annotations

import unittest

from kite_context.federated import SearchHit, cross_namespace_rrf


class FederatedTests(unittest.TestCase):
    def test_equal_local_ranks_preserve_namespace_order_and_identity(self) -> None:
        hits = cross_namespace_rrf(
            [
                ("crm-v1", [SearchHit(namespace="crm-v1", row_id="same")]),
                ("billing-v1", [SearchHit(namespace="billing-v1", row_id="same")]),
            ],
            top_k=2,
        )

        self.assertEqual(
            [(hit.namespace, hit.row_id) for hit in hits],
            [("crm-v1", "same"), ("billing-v1", "same")],
        )
        self.assertEqual(hits[0].score_info["namespace_rank"], 1)

    def test_invalid_parameters_and_duplicate_identities_fail_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "rrf_k"):
            cross_namespace_rrf([], top_k=1, rrf_k=-1)

        with self.assertRaisesRegex(ValueError, "duplicate namespace result group"):
            cross_namespace_rrf(
                [
                    ("crm-v1", [SearchHit(namespace="crm-v1", row_id="first")]),
                    ("crm-v1", [SearchHit(namespace="crm-v1", row_id="second")]),
                ],
                top_k=2,
            )

        repeated = SearchHit(namespace="crm-v1", row_id="same")
        with self.assertRaisesRegex(ValueError, "duplicate namespace-qualified hit"):
            cross_namespace_rrf(
                [("crm-v1", [repeated, repeated])],
                top_k=2,
            )


if __name__ == "__main__":
    unittest.main()
