from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kite_context.cli import main
from tests.test_contracts import apply_payload
from tests.test_databox_pilot import write_synthetic_checkout


class CliTests(unittest.TestCase):
    def test_databox_pilot_prepares_pending_local_review_without_provider_or_publish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = write_synthetic_checkout(root)
            output = root / "pilot-output"
            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(
                    [
                        "databox-pilot",
                        "--checkout",
                        str(paths.checkout),
                        "--ebird-observations",
                        str(paths.ebird_observations),
                        "--ebird-taxonomy",
                        str(paths.ebird_taxonomy),
                        "--gbif-occurrences",
                        str(paths.gbif_occurrences),
                        "--checkout-revision",
                        paths.checkout_revision,
                        "--source-observed-at",
                        paths.source_observed_at,
                        "--output",
                        str(output),
                        "--privacy-review-status",
                        "approved_for_local_test",
                        "--license-review-status",
                        "approved_for_local_test",
                        "--ebird-license",
                        "eBird test terms",
                        "--gbif-license",
                        "CC BY 4.0",
                        "--policy-reviewed-at",
                        "2026-07-31T12:00:00Z",
                    ]
                )

            self.assertEqual(result, 0, stderr.getvalue())
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["source_systems"], 2)
            self.assertEqual(payload["review_status"], "pending_context_review")
            self.assertTrue(payload["policy_review"]["approved_for_local_context"])
            self.assertFalse(payload["provider_calls"])
            self.assertFalse(payload["production_publication_enabled"])
            self.assertTrue(Path(payload["catalog_database"]).exists())
            self.assertTrue(Path(payload["summary_path"]).exists())
            self.assertFalse(any(output.glob("kiteexport_*.json")))

    def test_databox_pilot_fails_closed_while_policy_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = write_synthetic_checkout(root)
            stderr = StringIO()
            with redirect_stdout(StringIO()), redirect_stderr(stderr):
                result = main(
                    [
                        "databox-pilot",
                        "--checkout",
                        str(paths.checkout),
                        "--ebird-observations",
                        str(paths.ebird_observations),
                        "--ebird-taxonomy",
                        str(paths.ebird_taxonomy),
                        "--gbif-occurrences",
                        str(paths.gbif_occurrences),
                        "--checkout-revision",
                        paths.checkout_revision,
                        "--source-observed-at",
                        paths.source_observed_at,
                        "--output",
                        str(root / "pending-output"),
                    ]
                )

        self.assertEqual(result, 2)
        self.assertIn("privacy and license review", stderr.getvalue())

    def test_missing_optional_duckdb_fails_before_writing_core_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = write_synthetic_checkout(root)
            output = root / "pilot-output"
            stderr = StringIO()
            with patch(
                "kite_context.cli.importlib.util.find_spec",
                return_value=None,
            ), redirect_stdout(StringIO()), redirect_stderr(stderr):
                result = main(
                    [
                        "databox-pilot",
                        "--checkout",
                        str(paths.checkout),
                        "--ebird-observations",
                        str(paths.ebird_observations),
                        "--ebird-taxonomy",
                        str(paths.ebird_taxonomy),
                        "--gbif-occurrences",
                        str(paths.gbif_occurrences),
                        "--checkout-revision",
                        paths.checkout_revision,
                        "--source-observed-at",
                        paths.source_observed_at,
                        "--output",
                        str(output),
                        "--materialize-duckdb",
                    ]
                )

            self.assertEqual(result, 2)
            self.assertIn("requires the optional duckdb package", stderr.getvalue())
            self.assertFalse(output.exists())

    def test_inspect_receipt_binds_explicit_connection_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            path.write_text(json.dumps(apply_payload()), encoding="utf-8")
            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(
                    [
                        "inspect-receipt",
                        str(path),
                        "--connection-id",
                        "primary-turbopuffer",
                    ]
                )

        self.assertEqual(result, 0, stderr.getvalue())
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["connection_id"], "primary-turbopuffer")
        self.assertEqual(payload["embedding"]["dimensions"], 384)

    def test_snapshot_id_accepts_the_content_addressed_reference_shape(self) -> None:
        reference = {
            "connection_id": "primary-turbopuffer",
            "region": "gcp-us-central1",
            "namespace": "crm-v1",
            "row_id": "account-1",
            "apply_id": "apply-1",
            "artifact_hash": "a" * 64,
            "content_hash": "b" * 64,
            "source_uri": "postgres://crm/accounts",
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evidence.json"
            path.write_text(json.dumps([reference]), encoding="utf-8")
            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(["snapshot-id", str(path)])

        self.assertEqual(result, 0, stderr.getvalue())
        self.assertRegex(stdout.getvalue().strip(), r"^kitesnap_[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
