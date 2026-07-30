from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from kite_context.cli import main
from tests.test_contracts import apply_payload


class CliTests(unittest.TestCase):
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
