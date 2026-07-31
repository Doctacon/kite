"""Provider-neutral inspection and local governed-context rehearsal CLI."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from kite_context import __version__
from kite_context.evidence import EvidenceRef, EvidenceSnapshot
from kite_context.databox_pilot import (
    DataboxPilotPaths,
    build_databox_pilot_fixture,
    materialize_gbif_duckdb,
)
from kite_context.models import ContractError, IndexReceipt
from kite_context.vertical_slice import (
    GovernedReviewSession,
    prepare_governed_databox_vertical_slice,
)
from kite_context.workbench import WorkbenchApp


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

    pilot = commands.add_parser(
        "databox-pilot",
        help="prepare a provider-free two-source context rehearsal",
    )
    pilot.add_argument("--checkout", required=True, type=Path)
    pilot.add_argument("--ebird-observations", required=True, type=Path)
    pilot.add_argument("--ebird-taxonomy", required=True, type=Path)
    pilot.add_argument("--gbif-occurrences", required=True, type=Path)
    pilot.add_argument("--checkout-revision", required=True)
    pilot.add_argument(
        "--source-observed-at",
        required=True,
        help="ISO-8601 time represented by the captured source inputs.",
    )
    pilot.add_argument("--output", required=True, type=Path)
    pilot.add_argument("--max-taxa", type=int, default=12)
    pilot.add_argument("--max-ebird-observations", type=int, default=24)
    pilot.add_argument("--max-gbif-occurrences", type=int, default=24)
    pilot.add_argument(
        "--privacy-review-status",
        default="pending_operator_review",
    )
    pilot.add_argument(
        "--license-review-status",
        default="pending_operator_review",
    )
    pilot.add_argument(
        "--ebird-license",
        default="UNVERIFIED: operator must supply the applicable eBird terms",
    )
    pilot.add_argument(
        "--gbif-license",
        default="UNVERIFIED: operator must supply the applicable GBIF license",
    )
    pilot.add_argument(
        "--materialize-duckdb",
        action="store_true",
        help="also create the bounded GBIF relation using a caller-supplied DuckDB runtime",
    )
    pilot.add_argument(
        "--serve",
        action="store_true",
        help="serve the in-memory local review workbench after preparation",
    )
    pilot.add_argument("--host", default="127.0.0.1")
    pilot.add_argument("--port", type=int, default=8765)
    pilot.add_argument("--reviewer-id", default="local-pilot-operator")
    pilot.add_argument(
        "--policy-reviewed-at",
        help="ISO-8601 time of the explicit privacy/license review decision.",
    )
    return parser


def _pilot_summary(
    session: GovernedReviewSession,
    *,
    duckdb: dict[str, object] | None = None,
) -> dict[str, object]:
    kinds: dict[str, int] = {}
    for proposal in session.proposals:
        kinds[proposal.kind] = kinds.get(proposal.kind, 0) + 1
    return {
        "mode": "provider_free_local_evaluation",
        "fixture_id": session.rehearsal.fixture.fixture_id,
        "provider_calls": False,
        "production_publication_enabled": False,
        "source_systems": len(session.catalog.systems),
        "source_assets": len(session.catalog.assets),
        "source_versions": len(session.catalog.source_versions),
        "projection_versions": len(session.catalog.projection_versions),
        "retrieval_modes": list(session.rehearsal.retrieval_modes),
        "direct_relation": session.rehearsal.direct_relation_locator,
        "context_build_id": session.context_build.build_id,
        "proposal_count": len(session.proposals),
        "proposal_kinds": kinds,
        "review_status": "pending_context_review",
        "policy_review": session.rehearsal.fixture.manifest.policy_record(
            session.rehearsal.fixture.fixture_id
        ),
        "catalog_database": str(session.catalog.repository_path),
        "artifacts": [str(path.resolve()) for path in session.artifact_paths],
        "duckdb": duckdb,
    }


def _prepare_databox_pilot(args: argparse.Namespace) -> tuple[GovernedReviewSession, dict[str, object]]:
    if args.materialize_duckdb and importlib.util.find_spec("duckdb") is None:
        raise RuntimeError(
            "--materialize-duckdb requires the optional duckdb package; "
            "no pilot artifacts were prepared"
        )
    fixture = build_databox_pilot_fixture(
        DataboxPilotPaths(
            checkout=args.checkout,
            ebird_observations=args.ebird_observations,
            ebird_taxonomy=args.ebird_taxonomy,
            gbif_occurrences=args.gbif_occurrences,
            checkout_revision=args.checkout_revision,
            source_observed_at=args.source_observed_at,
        ),
        max_taxa=args.max_taxa,
        max_ebird_observations=args.max_ebird_observations,
        max_gbif_occurrences=args.max_gbif_occurrences,
        license_declarations={
            "ebird": args.ebird_license,
            "gbif": args.gbif_license,
        },
        privacy_review_status=args.privacy_review_status,
        license_review_status=args.license_review_status,
        policy_reviewer_id=args.reviewer_id,
        policy_reviewed_at=args.policy_reviewed_at,
    )
    session = prepare_governed_databox_vertical_slice(
        fixture,
        artifact_directory=args.output,
    )
    duckdb_summary: dict[str, object] | None = None
    if args.materialize_duckdb:
        materialization = materialize_gbif_duckdb(
            fixture,
            args.output / "gbif_documents.duckdb",
        )
        duckdb_summary = {
            "database_path": str(materialization.database_path),
            "relation": materialization.relation,
            "row_count": materialization.row_count,
            "logical_hash": materialization.logical_hash,
        }
    summary = _pilot_summary(session, duckdb=duckdb_summary)
    summary_path = args.output / "pilot-summary.json"
    summary_path.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    summary["summary_path"] = str(summary_path.resolve())
    return session, summary


def _serve_databox_workbench(
    session: GovernedReviewSession,
    *,
    host: str,
    port: int,
    reviewer_id: str,
) -> None:
    if host not in {"127.0.0.1", "localhost"}:
        raise ContractError("the unauthenticated pilot workbench may bind only to loopback")
    if type(port) is not int or not 1 <= port <= 65_535:
        raise ContractError("workbench port must be between 1 and 65535")
    reviewer_id = reviewer_id.strip()
    if not reviewer_id:
        raise ContractError("reviewer ID must be non-empty")
    from wsgiref.simple_server import make_server

    app = WorkbenchApp(
        session.workbench,
        decision_handler=lambda proposal_id, action, rationale: session.decide(
            proposal_id,
            action,
            rationale,
            reviewer_id=reviewer_id,
        ),
        export_handler=lambda: str(session.write_export()),
    )
    with make_server(host, port, app) as server:
        print(f"Kite workbench: http://{host}:{port}/inventory", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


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
        if args.command == "snapshot-id":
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
        session, summary = _prepare_databox_pilot(args)
        print(json.dumps(summary, indent=2, sort_keys=True))
        if args.serve:
            _serve_databox_workbench(
                session,
                host=args.host,
                port=args.port,
                reviewer_id=args.reviewer_id,
            )
        return 0
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
        json.JSONDecodeError,
    ) as exc:
        print(f"Kite contract error: {exc}", file=sys.stderr)
        return 2
