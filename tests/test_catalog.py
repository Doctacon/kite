from __future__ import annotations

from dataclasses import replace
import unittest

from kite_context.catalog import InMemoryCatalog, compatible_cards
from kite_context.models import CorpusCard, EmbeddingContract, IndexReceipt
from tests.test_contracts import apply_payload


def make_card(namespace: str, apply_id: str) -> CorpusCard:
    payload = apply_payload(namespace)
    payload["apply_id"] = apply_id
    return CorpusCard(
        receipt=IndexReceipt.from_buoy_apply(
            payload, connection_id="primary-turbopuffer"
        ),
        title=namespace,
        summary=f"Index {namespace}",
    )


class CatalogTests(unittest.TestCase):
    def test_registration_preserves_receipt_history_and_latest_pointer(self) -> None:
        first = make_card("crm-v1", "apply-1")
        second = make_card("crm-v1", "apply-2")
        catalog = InMemoryCatalog([first])
        catalog.register_receipt(second.receipt)

        self.assertEqual(catalog.cards(), (first,))
        self.assertEqual(
            catalog.history(first.locator), (first.receipt, second.receipt)
        )
        catalog.activate(second)
        self.assertEqual(catalog.cards(), (second,))
        edited = replace(second, title="Customer systems", enabled=False)
        catalog.activate(edited)
        self.assertEqual(catalog.cards(), (edited,))

    def test_compatibility_gates_connection_region_and_dimensions(self) -> None:
        accepted = make_card("crm-v1", "apply-1")
        wrong_connection = replace(
            make_card("billing-v1", "apply-2"),
            receipt=replace(
                make_card("billing-v1", "apply-2").receipt,
                locator=replace(
                    make_card("billing-v1", "apply-2").receipt.locator,
                    connection_id="secondary-turbopuffer",
                ),
            ),
        )
        result = compatible_cards(
            [accepted, wrong_connection],
            connection_id="primary-turbopuffer",
            region="gcp-us-central1",
            embedding=EmbeddingContract(
                "BAAI/bge-small-en-v1.5", "float32", 384
            ),
        )

        self.assertEqual(result.cards, (accepted,))
        self.assertEqual(result.exclusions, {"connection": 1})

    def test_compatibility_requires_dimensions(self) -> None:
        with self.assertRaisesRegex(ValueError, "explicit vector dimensions"):
            compatible_cards(
                [make_card("crm-v1", "apply-1")],
                connection_id="primary-turbopuffer",
                region="gcp-us-central1",
                embedding=EmbeddingContract(
                    "BAAI/bge-small-en-v1.5", "float32", None
                ),
            )


if __name__ == "__main__":
    unittest.main()
