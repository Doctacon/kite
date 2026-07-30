from __future__ import annotations

import unittest

from kite_context.models import ContractError, CorpusCard, IndexReceipt


def apply_payload(namespace: str = "github-doctacon-buoy-v1") -> dict[str, object]:
    return {
        "receipt_schema_version": 1,
        "command": "apply",
        "approved": True,
        "content_applied": True,
        "state_updated": True,
        "namespace": namespace,
        "region": "gcp-us-central1",
        "source_kind": "github_repo",
        "source": {
            "kind": "github_repo",
            "uri": "https://github.com/Doctacon/buoy",
            "title": "Doctacon/buoy",
            "attributes": {
                "repo_full_name": "Doctacon/buoy",
                "repo_owner": "Doctacon",
                "repo_name": "buoy",
                "repo_ref": "main",
                "commit_sha": "a" * 40,
                "repo_subdir": None,
            },
        },
        "site_id": "github-doctacon-buoy",
        "plan_id": "plan_123",
        "apply_id": "apply_123",
        "artifact_hash": "e" * 64,
        "embedding_model": "BAAI/bge-small-en-v1.5",
        "embedding_precision": "float32",
        "vector_dimensions": 384,
        "rows_upserted": 20,
        "rows_deleted": 2,
        "ranking": {
            "ranking_mode": "file",
            "ranking_profile": "repo_code",
            "ranking_pool": 100,
            "ranking_aggregation": "adaptive_sum_3",
        },
    }


class ContractTests(unittest.TestCase):
    def test_successful_buoy_apply_becomes_a_corpus_card(self) -> None:
        receipt = IndexReceipt.from_buoy_apply(
            apply_payload(), connection_id="primary-turbopuffer"
        )
        card = CorpusCard(
            receipt=receipt,
            title="Buoy",
            summary="Focused source indexing and retrieval",
            aliases=("source indexer",),
            tags=("search", "retrieval"),
        )

        self.assertEqual(card.namespace, "github-doctacon-buoy-v1")
        self.assertEqual(card.receipt.connection_id, "primary-turbopuffer")
        self.assertEqual(card.receipt.source["attributes"]["commit_sha"], "a" * 40)
        self.assertEqual(card.receipt.embedding.dimensions, 384)
        self.assertEqual(card.receipt.ranking.profile, "repo_code")
        self.assertEqual(card.to_dict()["receipt"]["apply_id"], "apply_123")

    def test_unapproved_or_uncommitted_apply_is_rejected(self) -> None:
        for field in ("approved", "content_applied", "state_updated"):
            payload = apply_payload()
            payload[field] = False
            with self.subTest(field=field), self.assertRaises(ContractError):
                IndexReceipt.from_buoy_apply(
                    payload, connection_id="primary-turbopuffer"
                )

    def test_receipt_requires_connection_and_vector_dimensions(self) -> None:
        with self.assertRaisesRegex(ContractError, "connection_id"):
            IndexReceipt.from_buoy_apply(apply_payload(), connection_id="")
        payload = apply_payload()
        del payload["vector_dimensions"]
        with self.assertRaisesRegex(ContractError, "vector_dimensions"):
            IndexReceipt.from_buoy_apply(
                payload, connection_id="primary-turbopuffer"
            )

    def test_receipt_rejects_contradictory_or_credentialed_source_and_bad_hash(self) -> None:
        contradictory = apply_payload()
        contradictory["source_kind"] = "database"
        with self.assertRaisesRegex(ContractError, "contradicts"):
            IndexReceipt.from_buoy_apply(
                contradictory, connection_id="primary-turbopuffer"
            )

        credentialed = apply_payload()
        credentialed["source"] = {
            **credentialed["source"],
            "uri": "https://user:secret@github.com/Doctacon/buoy",
        }
        with self.assertRaisesRegex(ContractError, "credentials"):
            IndexReceipt.from_buoy_apply(
                credentialed, connection_id="primary-turbopuffer"
            )

        bad_hash = apply_payload()
        bad_hash["artifact_hash"] = "sha256:short"
        with self.assertRaisesRegex(ContractError, "artifact_hash"):
            IndexReceipt.from_buoy_apply(
                bad_hash, connection_id="primary-turbopuffer"
            )


if __name__ == "__main__":
    unittest.main()
