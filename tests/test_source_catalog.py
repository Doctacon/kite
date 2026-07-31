from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
import hashlib
import unittest

from kite_context.models import ContractError, IndexReceipt
from kite_context.source_catalog import (
    Coverage,
    ProjectionActivation,
    ProjectionAttempt,
    ProjectionSpec,
    ProjectionVersion,
    ReceiptRecord,
    SourceAsset,
    SourceSystem,
    SourceVersion,
    canonical_json,
    transition_attempt,
)


NOW = "2026-07-31T12:00:00Z"
LATER = "2026-07-31T12:05:00Z"
DIGEST = "a" * 64


def complete_coverage() -> Coverage:
    return Coverage(
        scope="all rows in crm.customers snapshot 42",
        completeness="full",
        observed_at=NOW,
        basis="durable snapshot manifest and row count",
        included=("crm.customers",),
    )


class SourceCatalogModelTests(unittest.TestCase):
    def test_source_records_are_immutable_and_provider_neutral(self) -> None:
        system = SourceSystem(
            system_id="crm",
            name="Customer system",
            system_kind="database",
            created_at=NOW,
            metadata={"classification": {"level": "internal"}},
        )
        asset = SourceAsset(
            asset_id="crm-customers",
            system_id=system.system_id,
            name="Customers",
            asset_kind="relation",
            canonical_uri="urn:kite:asset:crm-customers",
            disposition="registered",
            disposition_rationale="Approved source for the bounded context build",
            authority_scope="Customer master records",
            created_at=NOW,
        )
        version = SourceVersion(
            version_id="crm-customers-v42",
            asset_id=asset.asset_id,
            observed_at=NOW,
            content_hash=DIGEST,
            durable_uri="s3://company-snapshots/crm/customers/42.parquet",
            coverage=complete_coverage(),
            reproducibility="immutable",
            acquisition_run_id="dlt-crm-snapshot-42",
        )

        self.assertEqual(version.coverage.completeness, "full")
        self.assertEqual(system.metadata["classification"]["level"], "internal")
        with self.assertRaises(TypeError):
            system.metadata["new"] = "value"  # type: ignore[index]
        with self.assertRaises(FrozenInstanceError):
            version.asset_id = "different"  # type: ignore[misc]

    def test_coverage_makes_uncertainty_and_sampling_explicit(self) -> None:
        with self.assertRaisesRegex(ContractError, "limitation"):
            Coverage(
                scope="website",
                completeness="partial",
                observed_at=NOW,
                basis="crawl manifest",
            )
        with self.assertRaisesRegex(ContractError, "sample_size"):
            Coverage(
                scope="website",
                completeness="sampled",
                observed_at=NOW,
                basis="random sample",
                limitations=("not an exhaustive crawl",),
            )
        sampled = Coverage(
            scope="website",
            completeness="sampled",
            observed_at=NOW,
            basis="random sample",
            limitations=("not an exhaustive crawl",),
            sample_size=100,
        )
        self.assertEqual(Coverage.from_dict(sampled.to_dict()), sampled)

    def test_non_secret_source_locators_reject_embedded_credentials(self) -> None:
        with self.assertRaisesRegex(ContractError, "credentials"):
            SourceAsset(
                asset_id="asset",
                system_id="system",
                name="Unsafe",
                asset_kind="relation",
                canonical_uri="postgres://user:secret@host/database",
                disposition="discovered",
                disposition_rationale="Awaiting a credential-free locator",
                authority_scope="Unknown",
                created_at=NOW,
            )
        for unsafe in (
            "https://example.com/data?api_key=SUPERSECRET",
            "https://example.com/data?apiKey=SUPERSECRET",
            "https://example.com/data?accessToken=SUPERSECRET",
            "https://example.com/data?providerToken=SUPERSECRET",
            "jdbc:postgresql://user:secret@example.com/database",
            (
                "https://example.com/data?redirect="
                "https%3A%2F%2Fuser%3Asecret%40example.net%2Fcallback"
            ),
            "https://example.com/data#access_token=SUPERSECRET",
            "https://example.com/data?X-Amz-Signature=SUPERSECRET",
        ):
            with self.subTest(unsafe=unsafe), self.assertRaisesRegex(
                ContractError, "credential"
            ):
                SourceAsset(
                    asset_id="asset",
                    system_id="system",
                    name="Unsafe",
                    asset_kind="document",
                    canonical_uri=unsafe,
                    disposition="discovered",
                    disposition_rationale="Awaiting a credential-free locator",
                    authority_scope="Unknown",
                    created_at=NOW,
                )

    def test_projection_spec_binds_an_explicit_physical_target(self) -> None:
        spec = ProjectionSpec(
            projection_id="crm-customers-g1",
            series_id="crm-customers-search",
            asset_id="crm-customers",
            source_version_id="crm-customers-v42",
            connection_id="search-primary",
            region="us-central1",
            namespace="kite-crm-customers-g1",
            created_at=NOW,
            configuration={
                "fixture_only": False,
                "expected_receipt_artifact_hash": f"sha256:{DIGEST}",
                "embedding": {
                    "model": "model@sha256:123",
                    "precision": "float32",
                    "dimensions": 384,
                },
                "ranking": {
                    "ranking_mode": "page",
                    "ranking_profile": "none",
                    "ranking_pool": 20,
                    "ranking_aggregation": "max",
                },
                "expected_receipt_source": {
                    "kind": "duckdb_relation",
                    "uri": "duckdb://crm/customers-v42",
                    "title": "CRM customers v42",
                    "attributes": {
                        "database_backend": "duckdb",
                        "database_source_id": "crm",
                        "database_relation": "customers_v42",
                    },
                },
                "expected_receipt_source_kind": "database",
                "expected_receipt_site_id": "crm-customers",
            },
        )

        self.assertEqual(
            spec.target_key,
            ("vector_index", "search-primary", "us-central1", "kite-crm-customers-g1"),
        )
        self.assertEqual(
            spec.configuration["expected_receipt_artifact_hash"], DIGEST
        )
        self.assertEqual(len(spec.spec_hash), 64)

        for missing in ("fixture_only", "embedding", "ranking"):
            incomplete = dict(spec.configuration)
            del incomplete[missing]
            with self.subTest(missing=missing), self.assertRaisesRegex(
                ContractError, missing
            ):
                replace(spec, configuration=incomplete)
        malformed_fixture = dict(spec.configuration)
        malformed_fixture["fixture_only"] = 1
        with self.assertRaisesRegex(ContractError, "fixture_only"):
            replace(spec, configuration=malformed_fixture)

        secret_source = {
            **dict(spec.configuration),
            "expected_receipt_source": {
                "kind": "website",
                "uri": "https://example.com/customers?access_token=secret",
                "title": "Customers",
                "attributes": {},
            },
            "expected_receipt_source_kind": "website",
        }
        with self.assertRaisesRegex(ContractError, "credential"):
            replace(spec, configuration=secret_source)

        with self.assertRaisesRegex(ContractError, "only target_kind=vector_index"):
            replace(spec, target_kind="custom", configuration={})

        missing_artifact = dict(spec.configuration)
        missing_artifact.pop("expected_receipt_artifact_hash")
        with self.assertRaisesRegex(ContractError, "expected_receipt_artifact_hash"):
            replace(spec, configuration=missing_artifact)

        for secret_key in (
            "provider_token",
            "sessionId",
            "APIKeyMaterial",
            "private_key",
            "privateKey",
            "private-key",
            "bearer",
        ):
            unsafe_configuration = {
                **dict(spec.configuration),
                secret_key: "SUPERSECRET",
            }
            with self.subTest(secret_key=secret_key), self.assertRaisesRegex(
                ContractError, "secret material"
            ):
                replace(spec, configuration=unsafe_configuration)

    def test_all_catalog_metadata_is_screened_for_sensitive_keys(self) -> None:
        with self.assertRaisesRegex(ContractError, "secret material"):
            SourceSystem(
                system_id="crm",
                name="Customer system",
                system_kind="database",
                created_at=NOW,
                metadata={"session_id": "SUPERSECRET"},
            )
        with self.assertRaisesRegex(ContractError, "credentials"):
            SourceSystem(
                system_id="crm",
                name="Customer system",
                system_kind="database",
                created_at=NOW,
                metadata={
                    "endpoint": "https://user:password@example.com?accessToken=secret"
                },
            )

    def test_sha256_fields_canonicalize_an_optional_prefix(self) -> None:
        version = SourceVersion(
            version_id="crm-customers-v42",
            asset_id="crm-customers",
            observed_at=NOW,
            content_hash=f"sha256:{DIGEST}",
            durable_uri="file:///snapshots/crm-v42.parquet",
            coverage=complete_coverage(),
            reproducibility="immutable",
            acquisition_run_id="dlt-crm-snapshot-42",
            schema_hash=f"sha256:{DIGEST}",
        )
        requested = ProjectionAttempt(
            attempt_id="attempt-1",
            projection_id="projection-1",
            source_version_id=version.version_id,
            idempotency_key="job-1",
            status="requested",
            started_at=NOW,
        )
        planned = transition_attempt(
            requested,
            "planned",
            at=LATER,
            plan_id="plan-1",
            artifact_hash=f"sha256:{DIGEST}",
        )

        self.assertEqual(version.content_hash, DIGEST)
        self.assertEqual(version.schema_hash, DIGEST)
        self.assertEqual(planned.artifact_hash, DIGEST)

    def test_attempt_lifecycle_requires_plan_receipt_and_failure_evidence(self) -> None:
        requested = ProjectionAttempt(
            attempt_id="attempt-1",
            projection_id="projection-1",
            source_version_id="source-v1",
            idempotency_key="job-1",
            status="requested",
            started_at=NOW,
        )
        planned = transition_attempt(
            requested,
            "planned",
            at=LATER,
            plan_id="plan-1",
            artifact_hash=DIGEST,
        )
        applying = transition_attempt(planned, "applying", at=LATER)
        succeeded = transition_attempt(
            applying, "succeeded", at=LATER, receipt_id="receipt-1"
        )

        self.assertEqual(succeeded.status, "succeeded")
        self.assertEqual(succeeded.completed_at, LATER)
        with self.assertRaisesRegex(ContractError, "cannot transition"):
            transition_attempt(succeeded, "failed", at=LATER)
        with self.assertRaisesRegex(ContractError, "failure_code"):
            transition_attempt(requested, "failed", at=LATER)
        failed = transition_attempt(
            requested,
            "failed",
            at=LATER,
            failure_code="plan_invalid",
            failure_message="artifact hash mismatch",
        )
        self.assertEqual(failed.failure_code, "plan_invalid")

    def test_projection_eligibility_rejects_retained_stale_rows(self) -> None:
        with self.assertRaisesRegex(ContractError, "retained stale"):
            ProjectionVersion(
                version_id="projection-v1",
                projection_id="projection-1",
                source_version_id="source-v1",
                attempt_id="attempt-1",
                receipt_id="receipt-1",
                created_at=NOW,
                coverage=complete_coverage(),
                eligibility="eligible",
                verification_status="applied_unverified",
                retained_stale_rows=1,
            )
        pending = ProjectionVersion(
            version_id="projection-v1",
            projection_id="projection-1",
            source_version_id="source-v1",
            attempt_id="attempt-1",
            receipt_id="receipt-1",
            created_at=NOW,
            coverage=complete_coverage(),
        )
        self.assertFalse(pending.may_activate)

    def test_receipt_record_detects_payload_tampering(self) -> None:
        payload = {
            "receipt_schema_version": 1,
            "command": "apply",
            "approved": True,
            "dry_run": False,
            "content_applied": True,
            "state_updated": True,
            "artifact_verified": True,
            "delete_stale": False,
            "namespace": "customers",
            "region": "local",
            "source_kind": "website",
            "source": {
                "kind": "website",
                "uri": "https://example.com/customers",
                "title": "Customers",
                "attributes": {},
            },
            "site_id": "customers",
            "plan_id": "plan-1",
            "apply_id": "apply-1",
            "artifact_hash": DIGEST,
            "embedding_model": "fixture-embedding-v1",
            "embedding_precision": "float32",
            "vector_dimensions": 8,
            "rows_upserted": 3,
            "rows_deleted": 0,
            "stale_rows_retained": 0,
            "ranking": {
                "ranking_mode": "page",
                "ranking_profile": "none",
                "ranking_pool": 20,
                "ranking_aggregation": "max",
            },
        }
        normalized = IndexReceipt.from_buoy_apply(
            payload, connection_id="fixture-connection"
        )
        receipt = ReceiptRecord.from_index_receipt(
            projection_id="projection-1",
            attempt_id="attempt-1",
            receipt=normalized,
            recorded_at=NOW,
            raw_payload=payload,
        )
        self.assertEqual(receipt.payload["rows_upserted"], 3)
        with self.assertRaisesRegex(ContractError, "schema version 1"):
            replace(receipt, schema_version=999)
        with self.assertRaisesRegex(ContractError, "does not match"):
            replace(receipt, payload_json=canonical_json({"rows_upserted": 4}))

    def test_rollback_activation_requires_a_distinct_previous_version(self) -> None:
        with self.assertRaisesRegex(ContractError, "different version"):
            ProjectionActivation(
                activation_id="activation-1",
                series_id="projection-series-1",
                projection_id="projection-1",
                version_id="version-1",
                previous_version_id="version-1",
                activated_at=NOW,
                actor_id="reviewer@example.com",
                reason="restore known-good version",
                action="rollback",
            )


if __name__ == "__main__":
    unittest.main()
