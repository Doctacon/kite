from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from kite_context.databox_pilot import (
    FIXTURE_CONNECTION_ID,
    DataboxPilotPaths,
    FixtureBuoyAdapter,
    build_databox_pilot_fixture,
    build_fixture_receipts,
    materialize_fixture,
    run_provider_free_rehearsal,
)
from kite_context.workbench import render_path


POLICY_REVIEWED_AT = "2026-07-31T12:00:00Z"


def write_synthetic_checkout(root: Path) -> DataboxPilotPaths:
    checkout = root / "databox"
    cassettes = checkout / "cassettes"
    cassettes.mkdir(parents=True)
    observations = {
        "results": [
            {
                "speciesCode": "amerob",
                "comName": "American Robin",
                "sciName": "Turdus migratorius",
                "obsDt": "2026-04-05 08:15",
                "howMany": 3,
                "countryCode": "US",
                "subnational1Code": "US-AZ",
                "subnational2Code": "US-AZ-013",
                "lat": 33.448376,
                "lng": -112.074036,
                "userDisplayName": "SECRET OBSERVER",
                "subId": "SECRET-CHECKLIST",
                "comments": "SECRET COMMENT",
            },
            {
                "speciesCode": "cangoo",
                "comName": "Canada Goose",
                "sciName": "Branta canadensis",
                "obsDt": "2026-04-06T09:00:00",
                "howMany": 5,
                "countryCode": "US",
                "subnational1Code": "US-AZ",
            },
            {
                "speciesCode": "private-bird",
                "comName": "Private Bird",
                "sciName": "Secretus privatus",
                "obsDt": "2026-04-07T10:00:00",
                "howMany": 1,
                "locationPrivate": True,
                "locName": "SECRET PRIVATE LOCATION",
                "subId": "PRIVATE-SUBMISSION",
            },
        ]
    }
    taxonomy = {
        "taxonomy": [
            {
                "speciesCode": "amerob",
                "comName": "American Robin",
                "sciName": "Turdus migratorius",
                "category": "species",
                "familySciName": "Turdidae",
                "order": "Passeriformes",
            },
            {
                "speciesCode": "cangoo",
                "comName": "Canada Goose",
                "sciName": "Branta canadensis",
                "category": "species",
                "familySciName": "Anatidae",
                "order": "Anseriformes",
            },
        ]
    }
    gbif = {
        "occurrences": [
            {
                "key": "gbif-sensitive-key-1",
                "scientificName": "Turdus migratorius (Linnaeus, 1758)",
                "acceptedScientificName": "Turdus migratorius (Linnaeus, 1758)",
                "vernacularName": "American Robin",
                "taxonKey": 2490719,
                "basisOfRecord": "HUMAN_OBSERVATION",
                "eventDate": "2026-04-05T12:00:00Z",
                "countryCode": "US",
                "stateProvince": "Arizona",
                "decimalLatitude": 33.448376,
                "decimalLongitude": -112.074036,
                "recordedBy": "SECRET GBIF RECORDER",
                "license": "https://creativecommons.org/licenses/by/4.0/",
            },
            {
                "key": "gbif-sensitive-key-2",
                "scientificName": "Branta canadensis",
                "vernacularName": "Canada Goose",
                "taxonKey": 2498036,
                "basisOfRecord": "OBSERVATION",
                "eventDate": "2026-04-06T13:00:00Z",
                "countryCode": "US",
                "stateProvince": "Arizona",
            },
            {
                "key": "gbif-only-key",
                "scientificName": "Corvus corax",
                "vernacularName": "Common Raven",
                "taxonKey": 2482503,
                "basisOfRecord": "OBSERVATION",
                "eventDate": "2026-04-07",
                "countryCode": "US",
            },
        ]
    }
    (cassettes / "ebird-observations.json").write_text(
        json.dumps(observations), encoding="utf-8"
    )
    (cassettes / "ebird-taxonomy.json").write_text(json.dumps(taxonomy), encoding="utf-8")
    (cassettes / "gbif-occurrences.json").write_text(json.dumps(gbif), encoding="utf-8")
    return DataboxPilotPaths(
        checkout=checkout,
        ebird_observations=Path("cassettes/ebird-observations.json"),
        ebird_taxonomy=Path("cassettes/ebird-taxonomy.json"),
        gbif_occurrences=Path("cassettes/gbif-occurrences.json"),
        checkout_revision="synthetic-databox-revision",
        source_observed_at="2026-04-08T00:00:00Z",
    )


def build_approved_fixture(paths: DataboxPilotPaths):
    return build_databox_pilot_fixture(
        paths,
        privacy_review_status="approved_for_local_test",
        license_review_status="approved_for_local_test",
        license_declarations={"ebird": "eBird test terms", "gbif": "CC BY 4.0"},
        policy_reviewer_id="fixture-policy-reviewer",
        policy_reviewed_at=POLICY_REVIEWED_AT,
    )


class DataboxFixtureTests(unittest.TestCase):
    def test_databox_vcr_yaml_response_body_is_supported_without_a_yaml_dependency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ebird = root / "ebird.yaml"
            gbif = root / "gbif.yaml"
            ebird.write_text(
                "interactions:\n"
                "- request:\n"
                "    body:\n"
                "      string: '[{\"speciesCode\":\"fake\",\"sciName\":\"Requestus should-not-load\"}]'\n"
                "  response:\n"
                "    body:\n"
                "      string: '[{\"speciesCode\":\"amerob\",\"comName\":\"American\n"
                "        Robin\",\"sciName\":\"Turdus migratorius\",\"obsDt\":\"2026-01-01\"}]'\n"
                "    status:\n"
                "      code: 200\n"
                "version: 1\n",
                encoding="utf-8",
            )
            gbif.write_text(
                "interactions:\n"
                "- response:\n"
                "    body:\n"
                "      string: '{\"results\":[{\"key\":1,\"scientificName\":\"Turdus migratorius\",\"license\":\"CC BY 4.0\"}]}'\n"
                "    status:\n"
                "      code: 200\n"
                "version: 1\n",
                encoding="utf-8",
            )
            fixture = build_databox_pilot_fixture(
                DataboxPilotPaths(
                    checkout=root,
                    ebird_observations=ebird,
                    ebird_taxonomy=ebird,
                    gbif_occurrences=gbif,
                    checkout_revision="fixture-revision",
                    source_observed_at="2026-01-02T00:00:00Z",
                )
            )

        self.assertIn("Turdus migratorius", fixture.ebird_scientific_names)
        self.assertNotIn("Requestus should-not-load", fixture.ebird_scientific_names)
        self.assertIn("Turdus migratorius", fixture.gbif_scientific_names)
        self.assertEqual(len(fixture.manifest.inputs), 2)
        self.assertEqual(fixture.manifest.record_licenses, ("CC BY 4.0",))

    def test_fixture_is_deterministic_bounded_and_privacy_allow_listed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_synthetic_checkout(Path(tmp))
            first = build_databox_pilot_fixture(
                paths,
                license_declarations={"ebird": "eBird test terms", "gbif": "CC BY 4.0"},
            )
            second = build_databox_pilot_fixture(
                paths,
                license_declarations={"ebird": "eBird test terms", "gbif": "CC BY 4.0"},
            )
            approved = build_approved_fixture(paths)

        self.assertEqual(first.fixture_id, second.fixture_id)
        self.assertEqual(first.fixture_id, approved.fixture_id)
        self.assertNotEqual(
            first.manifest.policy_record(first.fixture_id),
            approved.manifest.policy_record(approved.fixture_id),
        )
        self.assertEqual(first.ebird_document, second.ebird_document)
        self.assertEqual(first.gbif_relation, second.gbif_relation)
        self.assertFalse(first.manifest.provider_calls)
        self.assertEqual(dict(first.manifest.licenses)["gbif"], "CC BY 4.0")
        self.assertEqual(
            first.manifest.record_licenses,
            ("https://creativecommons.org/licenses/by/4.0/",),
        )
        self.assertEqual(
            dict(first.manifest.excluded_counts)[
                "ebird_observation_private_location_records"
            ],
            1,
        )
        self.assertEqual(len(first.gbif_relation), 3)
        rendered = first.ebird_document.content + "".join(
            item.content for item in first.gbif_relation
        )
        for forbidden in (
            "SECRET OBSERVER",
            "SECRET-CHECKLIST",
            "SECRET COMMENT",
            "SECRET GBIF RECORDER",
            "gbif-sensitive-key-1",
            "33.448376",
            "-112.074036",
            "Secretus privatus",
            "SECRET PRIVATE LOCATION",
            "PRIVATE-SUBMISSION",
        ):
            self.assertNotIn(forbidden, rendered)
        self.assertIn("US-AZ", rendered)
        self.assertNotIn("US-AZ-013", rendered)
        self.assertIn("Source key fingerprint", rendered)
        self.assertNotIn("08:15", rendered)
        self.assertEqual(first.manifest.checkout_revision, "synthetic-databox-revision")
        self.assertFalse(first.manifest.oracle_inputs_used)
        self.assertFalse(first.manifest.checkout_revision_verified)
        self.assertIn("ebird_document", dict(first.manifest.derivative_hashes))

    def test_private_records_are_excluded_when_observations_are_reused_as_taxonomy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_synthetic_checkout(Path(tmp))
            aliased = DataboxPilotPaths(
                checkout=paths.checkout,
                ebird_observations=paths.ebird_observations,
                ebird_taxonomy=paths.ebird_observations,
                gbif_occurrences=paths.gbif_occurrences,
                checkout_revision=paths.checkout_revision,
                source_observed_at=paths.source_observed_at,
            )
            fixture = build_databox_pilot_fixture(aliased)

        self.assertNotIn("Secretus privatus", fixture.ebird_document.content)
        self.assertEqual(
            dict(fixture.manifest.excluded_counts)[
                "ebird_taxonomy_private_location_records"
            ],
            1,
        )

    def test_materialization_writes_only_deterministic_sanitized_derivatives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = build_databox_pilot_fixture(write_synthetic_checkout(root))
            paths = materialize_fixture(fixture, root / "derived")
            names = {path.name for path in paths}
            combined = "".join(path.read_text(encoding="utf-8") for path in paths)

        self.assertEqual(
            names, {"manifest.json", "ebird_document.json", "gbif_documents.jsonl"}
        )
        self.assertIn(fixture.fixture_id, combined)
        self.assertIn('"raw_payload_copied_into_kite":false', combined)
        self.assertNotIn("SECRET OBSERVER", combined)
        self.assertNotIn("gbif-sensitive-key-1", combined)

    def test_inputs_outside_the_caller_checkout_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = write_synthetic_checkout(root)
            outside = root / "outside.json"
            outside.write_text("[]", encoding="utf-8")
            invalid = DataboxPilotPaths(
                checkout=paths.checkout,
                ebird_observations=outside,
                ebird_taxonomy=paths.ebird_taxonomy,
                gbif_occurrences=paths.gbif_occurrences,
                source_observed_at=paths.source_observed_at,
            )

            with self.assertRaisesRegex(ValueError, "inside the Databox checkout"):
                build_databox_pilot_fixture(invalid)

    def test_known_model_or_oracle_paths_are_rejected_from_blinded_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = write_synthetic_checkout(root)
            oracle_directory = paths.checkout / "transforms" / "ontology"
            oracle_directory.mkdir(parents=True)
            oracle = oracle_directory / "ebird-oracle.json"
            oracle.write_text(
                (paths.checkout / paths.ebird_observations).read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            invalid = DataboxPilotPaths(
                checkout=paths.checkout,
                ebird_observations=oracle,
                ebird_taxonomy=paths.ebird_taxonomy,
                gbif_occurrences=paths.gbif_occurrences,
                checkout_revision=paths.checkout_revision,
                source_observed_at=paths.source_observed_at,
            )

            with self.assertRaisesRegex(ValueError, "blinded preparation"):
                build_databox_pilot_fixture(invalid)

    def test_source_observation_time_is_named_in_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_synthetic_checkout(Path(tmp))
            invalid = DataboxPilotPaths(
                checkout=paths.checkout,
                ebird_observations=paths.ebird_observations,
                ebird_taxonomy=paths.ebird_taxonomy,
                gbif_occurrences=paths.gbif_occurrences,
                checkout_revision=paths.checkout_revision,
                source_observed_at="not-a-timestamp",
            )

            with self.assertRaisesRegex(ValueError, "source_observed_at"):
                build_databox_pilot_fixture(invalid)

    def test_fixture_identity_tampering_is_rejected_before_preparation(self) -> None:
        from dataclasses import replace

        with tempfile.TemporaryDirectory() as tmp:
            fixture = build_approved_fixture(write_synthetic_checkout(Path(tmp)))
            forged = replace(
                fixture,
                ebird_document=replace(
                    fixture.ebird_document,
                    content=fixture.ebird_document.content + "forged\n",
                ),
            )

        with self.assertRaisesRegex(ValueError, "derivative hashes"):
            forged.require_policy_approval()


class DataboxRehearsalTests(unittest.TestCase):
    def test_fixture_receipts_and_adapter_are_explicitly_provider_free(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = build_databox_pilot_fixture(write_synthetic_checkout(Path(tmp)))
        receipts = build_fixture_receipts(fixture)
        adapter = FixtureBuoyAdapter(fixture, receipts)

        self.assertEqual([item.source_kind for item in receipts], ["document", "database"])
        self.assertTrue(all(item.connection_id == FIXTURE_CONNECTION_ID for item in receipts))
        self.assertTrue(all(item.apply_id.startswith("apply_fixture_") for item in receipts))
        self.assertEqual(receipts[0].source["kind"], "local_file")
        self.assertEqual(receipts[1].source["kind"], "duckdb_relation")
        hits = adapter.search(receipts[1].namespace, "GBIF occurrence", top_k=2)
        self.assertEqual(len(hits), 2)
        self.assertTrue(all(hit.namespace == receipts[1].namespace for hit in hits))

    def test_end_to_end_rehearsal_reaches_both_sources_evidence_and_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = build_approved_fixture(write_synthetic_checkout(Path(tmp)))
        rehearsal = run_provider_free_rehearsal(fixture)

        self.assertEqual(len(rehearsal.receipts), 1)
        self.assertEqual(len(rehearsal.route), 1)
        self.assertEqual(
            {hit.namespace for hit in rehearsal.hits},
            {rehearsal.receipts[0].namespace, "direct-sqlite-databox-gbif"},
        )
        self.assertEqual(
            rehearsal.retrieval_modes,
            ("buoy_fixture_projection", "direct_sql_relation"),
        )
        self.assertRegex(rehearsal.snapshot.snapshot_id, r"^kitesnap_[0-9a-f]{64}$")
        self.assertEqual(len(rehearsal.proposals), 13)
        self.assertEqual(
            {proposal.kind for proposal in rehearsal.proposals},
            {"concept", "relationship", "business_key", "dv_mapping", "taxonomy"},
        )
        guidance = next(
            item
            for item in rehearsal.proposals
            if item.kind == "dv_mapping"
            and item.claim["components"][0]["component_type"] == "hub"
        )
        business_key = next(item for item in rehearsal.proposals if item.kind == "business_key")
        self.assertIn(business_key.proposal_id, guidance.dependencies)
        self.assertTrue(guidance.validation_requirements)
        dv_guidance = [item for item in rehearsal.proposals if item.kind == "dv_mapping"]
        self.assertEqual(len(dv_guidance), 5)
        self.assertTrue(all(len(item.claim["components"]) == 1 for item in dv_guidance))
        self.assertEqual(len(rehearsal.workbench.sources), 2)
        self.assertEqual(len(rehearsal.workbench.builds), 1)
        self.assertEqual(len(rehearsal.workbench.proposals), 13)
        for path in ("/inventory", "/context-build", "/reviews", "/releases"):
            status, page = render_path(rehearsal.workbench, path)
            self.assertEqual(status, "200 OK")
            self.assertIn("Kite operator workbench", page)

    def test_pending_policy_blocks_routing_and_context_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = build_databox_pilot_fixture(write_synthetic_checkout(Path(tmp)))

        with self.assertRaisesRegex(ValueError, "privacy and license review"):
            run_provider_free_rehearsal(fixture)


if __name__ == "__main__":
    unittest.main()
