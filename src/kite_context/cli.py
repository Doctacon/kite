"""Small provider-neutral CLI for inspecting Kite contracts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from kite_context import __version__
from kite_context.evidence import EvidenceRef, EvidenceSnapshot
from kite_context.models import ContractError, IndexReceipt


def _read_object(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ContractError(f"{path} must contain one JSON object")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kite",
        description="Inspect provider-neutral contracts for the Kite context layer.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")

    receipt = commands.add_parser(
        "inspect-receipt", help="validate a successful Buoy apply JSON receipt"
    )
    receipt.add_argument("path", type=Path)
    receipt.add_argument(
        "--connection-id",
        required=True,
        help="Non-secret stable name for the Turbopuffer account/connection.",
    )

    snapshot = commands.add_parser(
        "snapshot-id", help="derive an immutable ID from JSON evidence references"
    )
    snapshot.add_argument("path", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        raise
    if args.command is None:
        parser.print_help()
        return 0
    try:
        if args.command == "inspect-receipt":
            receipt = IndexReceipt.from_buoy_apply(
                _read_object(args.path),
                connection_id=args.connection_id,
            )
            print(json.dumps(receipt.to_dict(), indent=2, sort_keys=True))
            return 0
        payload = json.loads(args.path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ContractError(f"{args.path} must contain a JSON array")
        refs = [
            EvidenceRef(
                connection_id=item["connection_id"],
                region=item["region"],
                namespace=item["namespace"],
                row_id=item["row_id"],
                apply_id=item["apply_id"],
                artifact_hash=item["artifact_hash"],
                content_hash=item["content_hash"],
                source_uri=item["source_uri"],
            )
            for item in payload
        ]
        print(EvidenceSnapshot.create(refs).snapshot_id)
        return 0
    except (OSError, KeyError, TypeError, json.JSONDecodeError, ContractError) as exc:
        print(f"Kite contract error: {exc}", file=sys.stderr)
        return 2
