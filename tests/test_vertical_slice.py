from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from kite_context.databox_pilot import DataboxPilotPaths, build_databox_pilot_fixture
from kite_context.models import ContractError
from kite_context.storage import SQLiteRepository
from kite_context.vertical_slice import (
    prepare_governed_databox_vertical_slice,
    run_governed_databox_vertical_slice,
)
from kite_context.workbench import WorkbenchApp
from tests.test_databox_pilot import build_approved_fixture, write_synthetic_checkout
from tests.test_workbench import call_wsgi


class GovernedVerticalSliceTests(unittest.TestCase):
    def test_each_source_version_is_independent_of_the_other_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = write_synthetic_checkout(root)
            first_fixture = build_approved_fixture(paths)
            first = prepare_governed_databox_vertical_slice(
                first_fixture,
                artifact_directory=root / "first",
            )
            gbif_path = paths.checkout / paths.gbif_occurrences
            gbif = json.loads(gbif_path.read_text(encoding="utf-8"))
            gbif["occurrences"][0]["eventDate"] = "2026-04-09T00:00:00Z"
            gbif_path.write_text(json.dumps(gbif), encoding="utf-8")
            second_fixture = build_approved_fixture(
                DataboxPilotPaths(
                    checkout=paths.checkout,
                    ebird_observations=paths.ebird_observations,
                    ebird_taxonomy=paths.ebird_taxonomy,
                    gbif_occurrences=paths.gbif_occurrences,
                    checkout_revision="synthetic-databox-revision-with-gbif-change",
                    source_observed_at=paths.source_observed_at,
                )
            )
            second = prepare_governed_databox_vertical_slice(
                second_fixture,
                artifact_directory=root / "second",
            )

        self.assertEqual(first.catalog.source_versions[0], second.catalog.source_versions[0])
        self.assertNotEqual(first.catalog.source_versions[1], second.catalog.source_versions[1])
        self.assertEqual(first.catalog.projection_specs, second.catalog.projection_specs)
        self.assertEqual(first.catalog.receipts, second.catalog.receipts)
        self.assertEqual(first.catalog.projection_versions, second.catalog.projection_versions)

    def test_identical_source_and_policy_inputs_keep_content_identities_stable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = build_approved_fixture(write_synthetic_checkout(root))
            first = prepare_governed_databox_vertical_slice(
                fixture,
                artifact_directory=root / "first",
            )
            second = prepare_governed_databox_vertical_slice(
                fixture,
                artifact_directory=root / "second",
            )

        self.assertEqual(first.catalog.systems, second.catalog.systems)
        self.assertEqual(first.catalog.assets, second.catalog.assets)
        self.assertEqual(first.catalog.source_versions, second.catalog.source_versions)
        self.assertEqual(first.catalog.projection_specs, second.catalog.projection_specs)
        self.assertEqual(first.catalog.receipts, second.catalog.receipts)
        self.assertEqual(first.context_build.build_id, second.context_build.build_id)
        self.assertEqual(
            tuple(item.proposal_revision_id for item in first.proposals),
            tuple(item.proposal_revision_id for item in second.proposals),
        )

    def test_prepared_session_persists_catalog_and_routes_ui_decisions_to_governance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = build_approved_fixture(write_synthetic_checkout(root))
            session = prepare_governed_databox_vertical_slice(
                fixture,
                artifact_directory=root / "artifacts",
            )
            self.assertTrue(all(item.status == "pending" for item in session.workbench.proposals.values()))
            with SQLiteRepository(session.catalog.repository_path) as catalog:
                self.assertEqual(len(catalog.source_systems()), 2)
                self.assertEqual(len(catalog.source_assets()), 2)

            app = WorkbenchApp(
                session.workbench,
                decision_handler=lambda proposal_id, action, rationale: session.decide(
                    proposal_id,
                    action,
                    rationale,
                    reviewer_id="ui-reviewer",
                ),
                export_handler=lambda: str(session.write_export()),
            )
            status, _headers, review_page = call_wsgi(app, "GET", "/reviews")
            self.assertEqual(status, "200 OK")
            self.assertIn("Claim under review", review_page)
            self.assertIn("Read directly from source", review_page)
            self.assertIn("Search projection", review_page)
            self.assertIn("Pinned dependency revisions", review_page)
            taxonomy = next(item for item in session.proposals if item.kind == "taxonomy")
            aligned_name = str(taxonomy.payload["claim"]["source_value"])
            taxonomy_ui = session.workbench.proposals[taxonomy.proposal_id]
            self.assertTrue(
                all(
                    aligned_name.casefold() in detail.excerpt.casefold()
                    for detail in taxonomy_ui.evidence_details
                )
            )
            allowed_paths = {
                "ebird_document.json#/content",
                "gbif_documents.document_id",
                "gbif_documents.content",
            }
            self.assertTrue(
                all(
                    mapping["path"] in allowed_paths
                    for proposal in session.proposals
                    for mapping in proposal.payload["claim"]["source_mappings"]
                )
            )
            dv_proposals = [item for item in session.proposals if item.kind == "dv_mapping"]
            self.assertEqual(len(dv_proposals), 5)
            self.assertTrue(
                all(len(item.payload["claim"]["components"]) == 1 for item in dv_proposals)
            )
            satellite = next(
                item
                for item in dv_proposals
                if item.payload["claim"]["components"][0]["component_type"] == "satellite"
            )
            business_key = next(item for item in session.proposals if item.kind == "business_key")
            self.assertNotIn(business_key.proposal_id, satellite.dependencies)
            dv_mapping = next(item for item in session.proposals if item.kind == "dv_mapping")
            status, _headers, page = call_wsgi(
                app,
                "POST",
                f"/reviews/{dv_mapping.proposal_id}/decision",
                {"decision": "accept", "rationale": "Premature acceptance."},
            )
            self.assertEqual(status, "400 Bad Request")
            self.assertIn("requires every proposal dependency", page)
            self.assertEqual(
                session.workbench.proposals[dv_mapping.proposal_id].status,
                "pending",
            )

            concept = next(item for item in session.proposals if item.kind == "concept")
            concept_rationale = "The bounded evidence supports this concept."
            status, _headers, _page = call_wsgi(
                app,
                "POST",
                f"/reviews/{concept.proposal_id}/decision",
                {"decision": "accept", "rationale": concept_rationale},
            )
            self.assertEqual(status, "303 See Other")
            reviewed = session.workbench.proposals[concept.proposal_id]
            self.assertEqual(reviewed.status, "accepted")
            self.assertTrue(reviewed.decision_id.startswith("kitedec_"))
            self.assertEqual(reviewed.decision_reviewer_id, "ui-reviewer")
            self.assertTrue(reviewed.decision_at.endswith("Z"))
            self.assertEqual(
                next(iter(session.workbench.releases.values())).status,
                "ready_for_local_export",
            )
            replayed = session.decide(
                concept.proposal_id,
                "accept",
                concept_rationale,
                reviewer_id="ui-reviewer",
            )
            self.assertEqual(replayed.decision_id, reviewed.decision_id)

            status, headers, _page = call_wsgi(app, "POST", "/releases/export")
            self.assertEqual(status, "303 See Other")
            self.assertEqual(headers["Location"], "/releases")
            export_path = Path(session.workbench.last_export_path)
            self.assertTrue(export_path.exists())
            self.assertEqual(
                next(iter(session.workbench.releases.values())).status,
                "export_ready",
            )
            export_payload = json.loads(export_path.read_text(encoding="utf-8"))
            self.assertEqual(export_payload["boundary"], "export_only")
            self.assertEqual(
                export_payload["provenance"]["decisions"][0]["reviewer_id"],
                "ui-reviewer",
            )
            self.assertIn(
                "bounded evidence",
                export_payload["provenance"]["decisions"][0]["rationale"],
            )
            review_ledger = export_payload["provenance"]["review_ledger"]
            self.assertEqual(len(review_ledger["proposals"]), len(session.proposals))
            self.assertEqual(len(review_ledger["decisions"]), 1)
            self.assertTrue(review_ledger["pending_proposal_revision_ids"])
            self.assertTrue(export_payload["provenance"]["evidence_contents"])
            self.assertEqual(
                len(export_payload["provenance"]["catalog"]["receipts"]),
                1,
            )
            lifecycle = export_payload["provenance"]["catalog"]
            self.assertEqual(len(lifecycle["projection_attempts"]), 1)
            self.assertEqual(len(lifecycle["projection_activations"]), 1)
            self.assertEqual(lifecycle["projection_verifications"], [])
            projection = lifecycle["projection_versions"][0]
            attempt = lifecycle["projection_attempts"][0]
            receipt = lifecycle["receipts"][0]
            activation = lifecycle["projection_activations"][0]
            self.assertEqual(projection["attempt_id"], attempt["attempt_id"])
            self.assertEqual(projection["receipt_id"], receipt["receipt_id"])
            self.assertEqual(attempt["receipt_id"], receipt["receipt_id"])
            self.assertEqual(activation["version_id"], projection["version_id"])
            self.assertEqual(activation["activation_scope"], "local_evaluation")
            self.assertEqual(
                len(export_payload["provenance"]["catalog"]["fixture_manifests"]),
                1,
            )
            self.assertEqual(
                len(export_payload["provenance"]["catalog"]["fixture_source_links"]),
                2,
            )
            self.assertTrue(
                export_payload["provenance"]["catalog"]["policy_reviews"][0][
                    "approved_for_local_context"
                ]
            )
            session.artifact_paths[1].write_text("corrupted", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "failed verification"):
                session.create_export()

    def test_atomic_export_failure_and_divergent_target_do_not_advance_ui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = prepare_governed_databox_vertical_slice(
                build_approved_fixture(write_synthetic_checkout(root)),
                artifact_directory=root / "artifacts",
            )
            concept = next(item for item in session.proposals if item.kind == "concept")
            session.decide(
                concept.proposal_id,
                "accept",
                "Accept one bounded concept for export failure testing.",
                reviewer_id="ui-reviewer",
            )
            releases_before = dict(session.workbench.releases)
            with patch.object(
                session,
                "_publish_export_atomically",
                side_effect=OSError("simulated disk failure"),
            ):
                with self.assertRaisesRegex(OSError, "simulated disk failure"):
                    session.write_export()
            self.assertEqual(session.workbench.releases, releases_before)
            self.assertEqual(session.workbench.last_export_path, "")

            _release, candidate = session._build_export_unlocked()  # noqa: SLF001
            target = (
                session.artifact_paths[0].parent
                / f"{candidate.manifest_id}.json"
            )
            target.write_text("divergent bytes\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "different bytes"):
                session.write_export()
            self.assertEqual(session.workbench.releases, releases_before)
            self.assertEqual(session.workbench.last_export_path, "")
            self.assertFalse(any(target.parent.glob(f".{target.name}.*.tmp")))

    def test_atomic_export_is_idempotent_and_catalog_corruption_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = prepare_governed_databox_vertical_slice(
                build_approved_fixture(write_synthetic_checkout(root)),
                artifact_directory=root / "artifacts",
            )
            concept = next(item for item in session.proposals if item.kind == "concept")
            rationale = "Accept one bounded concept for idempotent export testing."
            session.decide(
                concept.proposal_id,
                "accept",
                rationale,
                reviewer_id="ui-reviewer",
            )
            first = session.write_export()
            first_bytes = first.read_bytes()
            replayed = session.decide(
                concept.proposal_id,
                "accept",
                rationale,
                reviewer_id="ui-reviewer",
            )
            self.assertEqual(replayed.status, "accepted")
            self.assertEqual(
                next(iter(session.workbench.releases.values())).status,
                "export_ready",
            )
            second = session.write_export()
            self.assertEqual(second, first)
            self.assertEqual(second.read_bytes(), first_bytes)

            with sqlite3.connect(session.catalog.repository_path) as connection:
                connection.execute("DELETE FROM projection_activations")
            with self.assertRaisesRegex(RuntimeError, "durable source catalog"):
                session.create_export()

    def test_session_catalog_snapshot_is_checked_before_manifest_construction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = prepare_governed_databox_vertical_slice(
                build_approved_fixture(write_synthetic_checkout(root)),
                artifact_directory=root / "artifacts",
            )
            concept = next(item for item in session.proposals if item.kind == "concept")
            session.decide(
                concept.proposal_id,
                "accept",
                "Accept one bounded concept for catalog validation.",
                reviewer_id="ui-reviewer",
            )
            attempt = session.catalog.projection_attempts[0]
            session.catalog = replace(
                session.catalog,
                projection_attempts=(replace(attempt, receipt_id="different-receipt"),),
            )
            with self.assertRaisesRegex(RuntimeError, "prepared session"):
                session.create_export()

    def test_unexpected_durable_lifecycle_rows_are_not_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = prepare_governed_databox_vertical_slice(
                build_approved_fixture(write_synthetic_checkout(root)),
                artifact_directory=root / "artifacts",
            )
            concept = next(item for item in session.proposals if item.kind == "concept")
            session.decide(
                concept.proposal_id,
                "accept",
                "Accept one bounded concept for catalog closure testing.",
                reviewer_id="ui-reviewer",
            )
            expected = session.catalog.projection_attempts[0]
            with SQLiteRepository(session.catalog.repository_path) as repository:
                requested = repository.projection_attempt_history(expected.attempt_id)[0]
                repository.start_projection_attempt(
                    replace(
                        requested,
                        attempt_id="unexpected-valid-attempt",
                        idempotency_key="unexpected-valid-job",
                    )
                )
            with self.assertRaisesRegex(RuntimeError, "prepared session"):
                session.create_export()

    def test_export_requires_semantically_valid_databox_policy_closure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = prepare_governed_databox_vertical_slice(
                build_approved_fixture(write_synthetic_checkout(root)),
                artifact_directory=root / "artifacts",
            )
            concept = next(item for item in session.proposals if item.kind == "concept")
            session.decide(
                concept.proposal_id,
                "accept",
                "Accept one bounded concept for policy closure validation.",
                reviewer_id="ui-reviewer",
            )
            release, valid_export = session._build_export_unlocked()  # noqa: SLF001
            provenance = valid_export.payload["provenance"]

            without_policy = {
                kind: list(records)
                for kind, records in provenance["catalog"].items()
            }
            without_policy["fixture_source_links"] = []
            without_policy["fixture_manifests"] = []
            without_policy["policy_reviews"] = []
            with self.assertRaisesRegex(ContractError, "Databox source versions require"):
                session.repository.export_release(
                    release.release_id,
                    catalog_provenance=without_policy,
                    evidence_contents=provenance["evidence_contents"],
                )

            for label, changes in (
                (
                    "pending statuses",
                    {
                        "privacy_review_status": "pending",
                        "license_review_status": "pending",
                    },
                ),
                ("missing reviewer", {"reviewer_id": None}),
                ("missing timestamp", {"reviewed_at": None}),
                (
                    "unverified declarations",
                    {
                        "license_declarations": {
                            "ebird": "unverified",
                            "gbif": "unverified",
                        }
                    },
                ),
                ("incomplete declarations", {"license_declarations": {"ebird": "test fixture"}}),
                ("contradictory record licenses", {"record_licenses": ["forged license"]}),
            ):
                with self.subTest(label=label):
                    forged_catalog = json.loads(
                        json.dumps(provenance["catalog"])
                    )
                    policy = forged_catalog["policy_reviews"][0]
                    policy.update(changes)
                    identity = {
                        key: value
                        for key, value in policy.items()
                        if key != "policy_review_id"
                    }
                    policy["policy_review_id"] = (
                        "kitepolicy_"
                        + hashlib.sha256(
                            json.dumps(
                                identity,
                                sort_keys=True,
                                separators=(",", ":"),
                                ensure_ascii=False,
                            ).encode("utf-8")
                        ).hexdigest()
                    )
                    with self.assertRaisesRegex(
                        ContractError, "semantically approved fixture policy"
                    ):
                        session.repository.export_release(
                            release.release_id,
                            catalog_provenance=forged_catalog,
                            evidence_contents=provenance["evidence_contents"],
                        )

            forged_secret_catalog = json.loads(json.dumps(provenance["catalog"]))
            secret_policy = forged_secret_catalog["policy_reviews"][0]
            secret_policy["apiKey"] = "SUPERSECRET"
            secret_identity = {
                key: value
                for key, value in secret_policy.items()
                if key != "policy_review_id"
            }
            secret_policy["policy_review_id"] = (
                "kitepolicy_"
                + hashlib.sha256(
                    json.dumps(
                        secret_identity,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest()
            )
            with self.assertRaisesRegex(ContractError, "secret material"):
                session.repository.export_release(
                    release.release_id,
                    catalog_provenance=forged_secret_catalog,
                    evidence_contents=provenance["evidence_contents"],
                )

    def test_export_reapplies_projection_activation_eligibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = prepare_governed_databox_vertical_slice(
                build_approved_fixture(write_synthetic_checkout(root)),
                artifact_directory=root / "artifacts",
            )
            concept = next(item for item in session.proposals if item.kind == "concept")
            session.decide(
                concept.proposal_id,
                "accept",
                "Accept one bounded concept for activation export validation.",
                reviewer_id="ui-reviewer",
            )
            release, valid_export = session._build_export_unlocked()  # noqa: SLF001
            provenance = valid_export.payload["provenance"]

            ineligible = json.loads(json.dumps(provenance["catalog"]))
            version = ineligible["projection_versions"][0]
            version["eligibility"] = "ineligible"
            version["eligibility_reason"] = "forged ineligible export record"
            version["retained_stale_rows"] = 1
            with self.assertRaisesRegex(ContractError, "ineligible projection version"):
                session.repository.export_release(
                    release.release_id,
                    catalog_provenance=ineligible,
                    evidence_contents=provenance["evidence_contents"],
                )

            nonsimulated_spec = json.loads(json.dumps(provenance["catalog"]))
            nonsimulated_spec["projection_specs"][0]["configuration"][
                "fixture_only"
            ] = False
            with self.assertRaisesRegex(ContractError, "fixture status"):
                session.repository.export_release(
                    release.release_id,
                    catalog_provenance=nonsimulated_spec,
                    evidence_contents=provenance["evidence_contents"],
                )

    def test_full_slice_preserves_mixed_review_and_exports_only_accepted_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = build_databox_pilot_fixture(
                write_synthetic_checkout(root),
                privacy_review_status="approved_for_local_test",
                license_review_status="approved_for_local_test",
                license_declarations={"ebird": "test fixture", "gbif": "CC BY 4.0"},
                policy_reviewer_id="fixture-policy-reviewer",
                policy_reviewed_at="2026-07-31T12:00:00Z",
            )
            result = run_governed_databox_vertical_slice(
                fixture, artifact_directory=root / "artifacts"
            )

            self.assertEqual(len(result.catalog.systems), 2)
            self.assertEqual(len(result.catalog.assets), 2)
            self.assertEqual(len(result.catalog.source_versions), 2)
            self.assertEqual(len(result.catalog.projection_versions), 1)
            self.assertEqual(len(result.context_build.source_version_ids), 2)
            self.assertEqual(len(result.context_build.projection_version_ids), 1)
            self.assertTrue(
                any(
                    envelope.projection_version_id is None
                    for envelope in result.context_build.envelopes
                )
            )
            self.assertTrue(all(path.exists() for path in result.artifact_paths))

            outcomes = {item.outcome for item in result.decisions}
            self.assertEqual(outcomes, {"accept", "request_changes"})
            governed_kinds = {item.kind for item in result.governed_revisions}
            self.assertIn("concept", governed_kinds)
            self.assertIn("relationship", governed_kinds)
            self.assertNotIn("business_key", governed_kinds)
            self.assertNotIn("dv_mapping", governed_kinds)
            released_kinds = {item.kind for item in result.release.governed_revisions}
            self.assertEqual(released_kinds, governed_kinds)
            self.assertEqual(result.export.payload["boundary"], "export_only")
            ledger = result.export.payload["provenance"]["review_ledger"]
            self.assertEqual(len(ledger["proposals"]), len(result.proposals))
            self.assertEqual(len(ledger["decisions"]), len(result.decisions))
            self.assertTrue(
                any(item["outcome"] == "request_changes" for item in ledger["decisions"])
            )
            self.assertEqual(
                next(iter(result.workbench.releases.values())).status,
                "ready_for_local_export",
            )

    def test_business_key_retains_conflicting_accepted_name_as_contrary_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = write_synthetic_checkout(root)
            # The synthetic helper includes authorship-only variation, which is
            # supporting evidence. Add an actual accepted-name conflict.
            gbif_path = paths.checkout / paths.gbif_occurrences
            payload = json.loads(gbif_path.read_text(encoding="utf-8"))
            payload["occurrences"][0]["acceptedScientificName"] = "Turdus example"
            gbif_path.write_text(json.dumps(payload), encoding="utf-8")
            fixture = build_approved_fixture(paths)
            result = run_governed_databox_vertical_slice(
                fixture, artifact_directory=root / "artifacts"
            )

        business_key = next(item for item in result.proposals if item.kind == "business_key")
        self.assertTrue(business_key.contradicting_evidence)
        taxonomy = next(item for item in result.proposals if item.kind == "taxonomy")
        self.assertTrue(taxonomy.contradicting_evidence)
        decision = next(
            item
            for item in result.decisions
            if item.proposal_revision_id == business_key.proposal_revision_id
        )
        self.assertEqual(decision.outcome, "request_changes")

    def test_direct_relation_corruption_blocks_export_without_crashing_ui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = prepare_governed_databox_vertical_slice(
                build_approved_fixture(write_synthetic_checkout(root)),
                artifact_directory=root / "artifacts",
            )
            concept = next(item for item in session.proposals if item.kind == "concept")
            session.decide(
                concept.proposal_id,
                "accept",
                "Accept one bounded concept before exercising export verification.",
                reviewer_id="ui-reviewer",
            )
            with sqlite3.connect(session.artifact_paths[3]) as connection:
                connection.execute(
                    "UPDATE gbif_documents SET content = 'corrupted' WHERE rowid = 1"
                )
            app = WorkbenchApp(
                session.workbench,
                export_handler=lambda: str(session.write_export()),
            )

            status, _headers, page = call_wsgi(app, "POST", "/releases/export")

        self.assertEqual(status, "400 Bad Request")
        self.assertIn("Export blocked", page)
        self.assertIn("relation failed logical verification", page)


if __name__ == "__main__":
    unittest.main()
