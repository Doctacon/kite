from __future__ import annotations

import unittest

from kite_context.models import ContractError, CorpusCard, IndexReceipt
from kite_context.routing import hybrid_route
from tests.test_contracts import apply_payload


def card(namespace: str, title: str, *tags: str) -> CorpusCard:
    return CorpusCard(
        receipt=IndexReceipt.from_buoy_apply(
            apply_payload(namespace), connection_id="primary-turbopuffer"
        ),
        title=title,
        summary=f"Knowledge about {title}",
        tags=tags,
    )


class RoutingTests(unittest.TestCase):
    def test_exact_descriptor_can_promote_a_semantically_close_card(self) -> None:
        cards = [
            card("crm-v1", "Customer relationship management", "accounts"),
            card("billing-v1", "Billing", "invoices"),
        ]
        route = hybrid_route(
            "How do billing invoices connect to accounts?",
            cards,
            semantic_scores={"crm-v1": 0.91, "billing-v1": 0.90},
            limit=2,
        )

        self.assertEqual([entry.namespace for entry in route], ["billing-v1", "crm-v1"])
        self.assertEqual(route[0].lexical_rank, 1)

    def test_nonfinite_scores_and_duplicate_namespace_cards_fail_closed(self) -> None:
        single = card("crm-v1", "CRM")
        with self.assertRaisesRegex(ContractError, "finite"):
            hybrid_route(
                "customer",
                [single],
                semantic_scores={"crm-v1": float("nan")},
            )
        with self.assertRaisesRegex(ContractError, "unique"):
            hybrid_route(
                "customer",
                [single, single],
                semantic_scores={"crm-v1": 1.0},
            )


if __name__ == "__main__":
    unittest.main()
