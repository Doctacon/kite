from __future__ import annotations

import unittest

from kite_context.evidence import Assertion
from kite_context.ports import AcceptedAssertion


class PublicationPortTests(unittest.TestCase):
    def test_only_accepted_assertions_cross_publication_boundary(self) -> None:
        accepted = Assertion("customer", "pays", "invoice", "kitesnap_1", "accepted")
        self.assertEqual(AcceptedAssertion(accepted).assertion, accepted)
        with self.assertRaisesRegex(ValueError, "only accepted"):
            AcceptedAssertion(
                Assertion("customer", "pays", "invoice", "kitesnap_1", "proposed")
            )


if __name__ == "__main__":
    unittest.main()
