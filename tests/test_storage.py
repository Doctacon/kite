from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from kite_context.models import ContractError, IndexReceipt
from kite_context.source_catalog import (
    Coverage,
    ProjectionActivation,
    ProjectionAttempt,
    ProjectionSpec,
    ProjectionVerification,
    ProjectionVersion,
    ReceiptRecord,
    SourceAsset,
    SourceSystem,
    SourceVersion,
    canonical_json,
)
from kite_context.storage import SCHEMA_VERSION, SQLiteRepository


NOW = "2026-07-31T12:00:00Z"
LATER = "2026-07-31T12:05:00Z"
EARLIER = "2026-07-31T11:59:00Z"
DIGEST = "a" * 64
SOURCE_CONTRACT = {
    "kind": "website",
    "uri": "https://example.com/customers",
    "title": "Customers",
    "attributes": {},
}
EMBEDDING_CONFIGURATION = {
    "model": "fixture-embedding-v1",
    "precision": "float32",
    "dimensions": 8,
}
RANKING_CONFIGURATION = {
    "ranking_mode": "page",
    "ranking_profile": "none",
    "ranking_pool": 20,
    "ranking_aggregation": "max",
}


def coverage(version: str = "snapshot-1") -> Coverage:
    return Coverage(
        scope=f"all rows in {version}",
        completeness="full",
        observed_at=NOW,
        basis="durable manifest and row count",
    )


def seed_catalog(
    repository: SQLiteRepository,
    *,
    fixture_only: bool = False,
) -> tuple[ProjectionSpec, SourceVersion]:
    repository.add_source_system(
        SourceSystem(
            system_id="crm",
            name="Customer system",
            system_kind="database",
            created_at=NOW,
        )
    )
    repository.add_source_asset(
        SourceAsset(
            asset_id="crm-customers",
            system_id="crm",
            name="Customers",
            asset_kind="relation",
            canonical_uri="urn:kite:crm:customers",
            disposition="registered",
            disposition_rationale="Approved test source",
            authority_scope="Customer master records",
            created_at=NOW,
        )
    )
    source_version = SourceVersion(
        version_id="source-v1",
        asset_id="crm-customers",
        observed_at=NOW,
        content_hash=DIGEST,
        durable_uri="file:///snapshots/crm-v1.parquet",
        coverage=coverage(),
        reproducibility="immutable",
        acquisition_run_id="fixture-load-v1",
    )
    repository.add_source_version(source_version)
    spec = ProjectionSpec(
        projection_id="projection-1-g1",
        series_id="projection-1",
        asset_id="crm-customers",
        source_version_id="source-v1",
        connection_id="search-primary",
        region="us-central1",
        namespace="crm-customers-g1",
        created_at=NOW,
        configuration={
            "fixture_only": fixture_only,
            "expected_receipt_artifact_hash": DIGEST,
            "expected_receipt_source": SOURCE_CONTRACT,
            "expected_receipt_source_kind": "website",
            "expected_receipt_site_id": "crm-customers",
            "embedding": EMBEDDING_CONFIGURATION,
            "ranking": RANKING_CONFIGURATION,
        },
    )
    repository.add_projection_spec(spec)
    return spec, source_version


def requested_attempt(
    *,
    attempt_id: str = "attempt-1",
    source_version_id: str = "source-v1",
    idempotency_key: str = "job-1",
    projection_id: str = "projection-1-g1",
    started_at: str = NOW,
) -> ProjectionAttempt:
    return ProjectionAttempt(
        attempt_id=attempt_id,
        projection_id=projection_id,
        source_version_id=source_version_id,
        idempotency_key=idempotency_key,
        status="requested",
        started_at=started_at,
    )


def receipt_record(
    attempt_id: str,
    receipt_id: str,
    *,
    projection_id: str = "projection-1-g1",
    namespace: str = "crm-customers-g1",
) -> ReceiptRecord:
    payload = {
        "receipt_schema_version": 1,
        "command": "apply",
        "approved": True,
        "dry_run": False,
        "content_applied": True,
        "state_updated": True,
        "artifact_verified": True,
        "delete_stale": False,
        "region": "us-central1",
        "namespace": namespace,
        "source_kind": "website",
        "source": SOURCE_CONTRACT,
        "site_id": "crm-customers",
        "plan_id": f"plan-{attempt_id}",
        "apply_id": f"apply-{receipt_id}",
        "artifact_hash": DIGEST,
        "embedding_model": "fixture-embedding-v1",
        "embedding_precision": "float32",
        "vector_dimensions": 8,
        "rows_upserted": 10,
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
        payload, connection_id="search-primary"
    )
    return ReceiptRecord.from_index_receipt(
        projection_id=projection_id,
        attempt_id=attempt_id,
        receipt=normalized,
        recorded_at=LATER,
        raw_payload=payload,
    )


def complete_attempt(
    repository: SQLiteRepository,
    *,
    attempt_id: str,
    source_version_id: str,
    idempotency_key: str,
    receipt_id: str,
    version_id: str,
    eligibility: str = "eligible",
    eligibility_reason: str | None = None,
    projection_id: str = "projection-1-g1",
    namespace: str = "crm-customers-g1",
    verification_status: str = "applied_unverified",
    independently_verify: bool = True,
    started_at: str = NOW,
) -> ProjectionVersion:
    repository.start_projection_attempt(
        requested_attempt(
            attempt_id=attempt_id,
            source_version_id=source_version_id,
            idempotency_key=idempotency_key,
            projection_id=projection_id,
            started_at=started_at,
        )
    )
    repository.transition_projection_attempt(
        attempt_id,
        "planned",
        at=LATER,
        plan_id=f"plan-{attempt_id}",
        artifact_hash=DIGEST,
    )
    repository.transition_projection_attempt(attempt_id, "applying", at=LATER)
    receipt = receipt_record(
        attempt_id,
        receipt_id,
        projection_id=projection_id,
        namespace=namespace,
    )
    repository.append_receipt(receipt)
    repository.transition_projection_attempt(
        attempt_id, "succeeded", at=LATER, receipt_id=receipt.receipt_id
    )
    version = ProjectionVersion(
        version_id=version_id,
        projection_id=projection_id,
        source_version_id=source_version_id,
        attempt_id=attempt_id,
        receipt_id=receipt.receipt_id,
        created_at=LATER,
        coverage=coverage(source_version_id),
        eligibility=eligibility,
        verification_status=verification_status,
        eligibility_reason=eligibility_reason,
    )
    repository.add_projection_version(version)
    if independently_verify:
        repository.record_projection_verification(
            ProjectionVerification(
                verification_id=f"verification-{version_id}",
                version_id=version_id,
                receipt_id=receipt.receipt_id,
                outcome="verified",
                verified_at=LATER,
                verifier_id="fixture-verifier",
                method="receipt_schema_v1_and_source_binding",
                evidence_hash=receipt.payload_sha256,
                rationale="Exact receipt, plan, artifact, target, and source binding passed.",
            )
        )
    return version


def create_development_v1_schema(connection: sqlite3.Connection) -> None:
    """Create the exact empty pre-scope development schema accepted by v2."""

    connection.row_factory = sqlite3.Row
    SQLiteRepository._migrate_v1(connection)  # noqa: SLF001
    connection.executescript(
        """
        DROP INDEX activations_by_series_scope;
        DROP INDEX verifications_by_outcome;
        DROP TABLE projection_verifications;
        DROP TABLE projection_activations;
        CREATE TABLE projection_activations (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            activation_id TEXT NOT NULL UNIQUE,
            series_id TEXT NOT NULL,
            projection_id TEXT NOT NULL REFERENCES projection_specs(projection_id),
            version_id TEXT NOT NULL REFERENCES projection_versions(version_id),
            previous_version_id TEXT REFERENCES projection_versions(version_id),
            action TEXT NOT NULL,
            payload_json TEXT NOT NULL
        );
        INSERT INTO schema_migrations(version, applied_at)
        VALUES (1, '2026-07-31T00:00:00Z');
        PRAGMA user_version = 1;
        """
    )


def complete_second_generation(repository: SQLiteRepository) -> ProjectionVersion:
    source_v2 = SourceVersion(
        version_id="source-v2",
        asset_id="crm-customers",
        observed_at=LATER,
        content_hash="b" * 64,
        durable_uri="file:///snapshots/crm-v2.parquet",
        coverage=coverage("snapshot-2"),
        reproducibility="immutable",
        acquisition_run_id="fixture-load-v2",
        predecessor_version_id="source-v1",
    )
    repository.add_source_version(source_v2)
    repository.add_projection_spec(
        ProjectionSpec(
            projection_id="projection-1-g2",
            series_id="projection-1",
            asset_id="crm-customers",
            source_version_id="source-v2",
            connection_id="search-primary",
            region="us-central1",
            namespace="crm-customers-g2",
            created_at=LATER,
            generation=2,
            configuration={
                "fixture_only": False,
                "expected_receipt_artifact_hash": DIGEST,
                "expected_receipt_source": SOURCE_CONTRACT,
                "expected_receipt_source_kind": "website",
                "expected_receipt_site_id": "crm-customers",
                "embedding": EMBEDDING_CONFIGURATION,
                "ranking": RANKING_CONFIGURATION,
            },
        )
    )
    return complete_attempt(
        repository,
        attempt_id="attempt-2",
        source_version_id="source-v2",
        idempotency_key="job-2",
        receipt_id="receipt-2",
        version_id="projection-v2",
        projection_id="projection-1-g2",
        namespace="crm-customers-g2",
        started_at=LATER,
    )


class SQLiteRepositoryTests(unittest.TestCase):
    def test_concurrent_first_open_serializes_schema_initialization(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "concurrent-catalog.sqlite3"
            worker_count = 8
            barrier = threading.Barrier(worker_count)

            def open_catalog() -> int:
                barrier.wait()
                with SQLiteRepository(database) as repository:
                    return repository.schema_version

            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                versions = tuple(executor.map(lambda _index: open_catalog(), range(worker_count)))

        self.assertEqual(versions, (SCHEMA_VERSION,) * worker_count)

    def test_schema_initialization_is_versioned_and_reopen_safe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "catalog.sqlite3"
            with SQLiteRepository(database) as repository:
                self.assertEqual(repository.schema_version, SCHEMA_VERSION)
                seed_catalog(repository)
            with SQLiteRepository(database) as reopened:
                self.assertEqual(reopened.schema_version, SCHEMA_VERSION)
                self.assertEqual(reopened.get_source_system("crm").name, "Customer system")
                self.assertEqual(len(reopened.source_version_history("crm-customers")), 1)

    def test_development_v1_schema_migrates_to_scoped_verification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "old-catalog.sqlite3"
            with sqlite3.connect(database) as connection:
                create_development_v1_schema(connection)

            with SQLiteRepository(database) as repository:
                self.assertEqual(repository.schema_version, SCHEMA_VERSION)
                columns = {
                    row[1]
                    for row in repository._connection.execute(  # noqa: SLF001
                        "PRAGMA table_info(projection_activations)"
                    ).fetchall()
                }
                tables = {
                    row[0]
                    for row in repository._connection.execute(  # noqa: SLF001
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
            self.assertIn("activation_scope", columns)
            self.assertIn("projection_verifications", tables)

    def test_partial_v1_schema_fails_closed_before_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "partial-old-catalog.sqlite3"
            with sqlite3.connect(database) as connection:
                connection.executescript(
                    """
                    CREATE TABLE schema_migrations (
                        version INTEGER PRIMARY KEY,
                        applied_at TEXT NOT NULL
                    );
                    INSERT INTO schema_migrations VALUES (1, '2026-07-31T00:00:00Z');
                    CREATE TABLE projection_specs (projection_id TEXT PRIMARY KEY);
                    PRAGMA user_version = 1;
                    """
                )

            with self.assertRaisesRegex(ContractError, "fingerprint"):
                SQLiteRepository(database)

            with sqlite3.connect(database) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_weakened_v1_relationship_constraint_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "weakened-old-catalog.sqlite3"
            with sqlite3.connect(database) as connection:
                create_development_v1_schema(connection)
                connection.executescript(
                    """
                    DROP TABLE source_assets;
                    CREATE TABLE source_assets (
                        asset_id TEXT PRIMARY KEY,
                        system_id TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    """
                )

            with self.assertRaisesRegex(ContractError, "fingerprint"):
                SQLiteRepository(database)

            with sqlite3.connect(database) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_populated_v1_verification_requires_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "verified-old-catalog.sqlite3"
            with sqlite3.connect(database) as connection:
                create_development_v1_schema(connection)
                connection.executescript(
                    """
                    CREATE TABLE projection_verifications (
                        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                        verification_id TEXT NOT NULL UNIQUE,
                        version_id TEXT NOT NULL UNIQUE
                            REFERENCES projection_versions(version_id),
                        receipt_id TEXT NOT NULL REFERENCES receipts(receipt_id),
                        outcome TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    INSERT INTO projection_verifications(
                        verification_id, version_id, receipt_id,
                        outcome, payload_json
                    ) VALUES (
                        'legacy-verification', 'legacy-version', 'legacy-receipt',
                        'verified', '{}'
                    );
                    """
                )

            with self.assertRaisesRegex(ContractError, "requires a local catalog rebuild"):
                SQLiteRepository(database)

            with sqlite3.connect(database) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_populated_v1_projection_lifecycle_requires_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "populated-old-catalog.sqlite3"
            with sqlite3.connect(database) as connection:
                create_development_v1_schema(connection)
                connection.execute(
                    """
                    INSERT INTO projection_versions(
                        version_id, projection_id, source_version_id,
                        attempt_id, receipt_id, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "legacy-version",
                        "legacy-projection",
                        "legacy-source",
                        "legacy-attempt",
                        "legacy-receipt",
                        "{}",
                    ),
                )

            with self.assertRaisesRegex(ContractError, "requires a local catalog rebuild"):
                SQLiteRepository(database)

    def test_integrity_audit_and_complete_ordered_lifecycle_lists(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )

            self.assertIsNone(repository.verify_integrity())
            self.assertEqual(
                repository.projection_attempts(),
                (repository.get_projection_attempt("attempt-1"),),
            )
            self.assertEqual(
                repository.receipts(),
                (repository.get_receipt(version.receipt_id),),
            )
            self.assertEqual(repository.projection_versions(), (version,))

    def test_integrity_audit_detects_materialized_column_and_revision_tampering(self) -> None:
        cases = (
            (
                "UPDATE projection_specs SET namespace = 'tampered'",
                "namespace contradicts",
            ),
            (
                "UPDATE projection_attempts SET status = 'failed'",
                "status contradicts",
            ),
            (
                "UPDATE projection_attempts SET revision = 99",
                "inconsistent revision history",
            ),
            (
                "UPDATE projection_attempt_events SET to_status = 'failed' WHERE revision = 1",
                "to_status contradicts",
            ),
        )
        for statement, message in cases:
            with self.subTest(statement=statement), SQLiteRepository() as repository:
                seed_catalog(repository)
                complete_attempt(
                    repository,
                    attempt_id="attempt-1",
                    source_version_id="source-v1",
                    idempotency_key="job-1",
                    receipt_id="receipt-1",
                    version_id="projection-v1",
                )
                repository._connection.execute(statement)  # noqa: SLF001

                with self.assertRaisesRegex(ContractError, message):
                    repository.verify_integrity()

    def test_integrity_audit_runs_foreign_key_check(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository._connection.execute("PRAGMA foreign_keys = OFF")  # noqa: SLF001
            repository._connection.execute(  # noqa: SLF001
                "UPDATE source_assets SET system_id = 'missing-system'"
            )
            repository._connection.execute("PRAGMA foreign_keys = ON")  # noqa: SLF001

            with self.assertRaisesRegex(ContractError, "foreign-key violation"):
                repository.verify_integrity()

    def test_integrity_audit_reconstructs_attempt_transitions_and_event_time(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )
            repository._connection.execute(  # noqa: SLF001
                "DELETE FROM projection_attempt_events WHERE revision IN (1, 2)"
            )
            repository._connection.execute(  # noqa: SLF001
                """
                UPDATE projection_attempt_events
                SET revision = 1, from_status = 'requested'
                WHERE revision = 3
                """
            )
            repository._connection.execute(  # noqa: SLF001
                "UPDATE projection_attempts SET revision = 1"
            )

            with self.assertRaisesRegex(ContractError, "invalid state transition"):
                repository.verify_integrity()

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )
            repository._connection.execute(  # noqa: SLF001
                """
                UPDATE projection_attempt_events
                SET occurred_at = '2026-07-31T12:06:00Z'
                WHERE revision = 3
                """
            )

            with self.assertRaisesRegex(ContractError, "prior snapshot"):
                repository.verify_integrity()

    def test_integrity_audit_rechecks_source_version_causality(self) -> None:
        with SQLiteRepository() as repository:
            _spec, source = seed_catalog(repository)
            successor = SourceVersion(
                version_id="source-v2",
                asset_id=source.asset_id,
                observed_at=LATER,
                content_hash="b" * 64,
                durable_uri="file:///snapshots/crm-v2.parquet",
                coverage=coverage("snapshot-2"),
                reproducibility="immutable",
                acquisition_run_id="fixture-v2",
                predecessor_version_id=source.version_id,
            )
            repository.add_source_version(successor)
            regressive_payload = canonical_json(
                replace(successor, observed_at=EARLIER).to_dict()
            )
            repository._connection.execute(  # noqa: SLF001
                "UPDATE source_versions SET payload_json = ? WHERE version_id = ?",
                (regressive_payload, successor.version_id),
            )

            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.verify_integrity()

        with SQLiteRepository() as repository:
            _spec, source = seed_catalog(repository)
            successor = SourceVersion(
                version_id="source-v2",
                asset_id=source.asset_id,
                observed_at=NOW,
                content_hash="b" * 64,
                durable_uri="file:///snapshots/crm-v2.parquet",
                coverage=coverage("snapshot-2"),
                reproducibility="immutable",
                acquisition_run_id="fixture-v2",
                predecessor_version_id=source.version_id,
            )
            repository.add_source_version(successor)
            cyclic_source = replace(
                source, predecessor_version_id=successor.version_id
            )
            repository._connection.execute(  # noqa: SLF001
                """
                UPDATE source_versions
                SET predecessor_version_id = ?, payload_json = ?
                WHERE version_id = ?
                """,
                (
                    successor.version_id,
                    canonical_json(cyclic_source.to_dict()),
                    source.version_id,
                ),
            )

            with self.assertRaisesRegex(ContractError, "contains a cycle"):
                repository.verify_integrity()

    def test_integrity_audit_replays_projection_series_and_receipt_semantics(self) -> None:
        with SQLiteRepository() as repository:
            _spec, _source = seed_catalog(repository)
            version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )
            stale_version = replace(
                version,
                eligibility="pending_review",
                retained_stale_rows=1,
            )
            repository._connection.execute(  # noqa: SLF001
                "UPDATE projection_versions SET payload_json = ? WHERE version_id = ?",
                (canonical_json(stale_version.to_dict()), version.version_id),
            )

            with self.assertRaisesRegex(ContractError, "retained stale rows"):
                repository.verify_integrity()

        with SQLiteRepository() as repository:
            spec, _source = seed_catalog(repository)
            repository.add_source_asset(
                SourceAsset(
                    asset_id="crm-orders",
                    system_id="crm",
                    name="Orders",
                    asset_kind="relation",
                    canonical_uri="urn:kite:crm:orders",
                    disposition="registered",
                    disposition_rationale="Approved test source",
                    authority_scope="Customer order records",
                    created_at=NOW,
                )
            )
            repository.add_source_version(
                SourceVersion(
                    version_id="orders-v1",
                    asset_id="crm-orders",
                    observed_at=NOW,
                    content_hash="b" * 64,
                    durable_uri="file:///snapshots/orders-v1.parquet",
                    coverage=coverage("orders-v1"),
                    reproducibility="immutable",
                    acquisition_run_id="fixture-orders-v1",
                )
            )
            other_spec = replace(
                spec,
                projection_id="orders-projection-g2",
                series_id="orders-projection",
                asset_id="crm-orders",
                source_version_id="orders-v1",
                namespace="crm-orders-g2",
                generation=2,
            )
            repository.add_projection_spec(other_spec)
            cross_asset_series = replace(other_spec, series_id=spec.series_id)
            repository._connection.execute(  # noqa: SLF001
                """
                UPDATE projection_specs
                SET series_id = ?, payload_json = ?
                WHERE projection_id = ?
                """,
                (
                    spec.series_id,
                    canonical_json(cross_asset_series.to_dict()),
                    other_spec.projection_id,
                ),
            )

            with self.assertRaisesRegex(ContractError, "different source assets"):
                repository.verify_integrity()

    def test_integrity_audit_replays_verification_and_activation_eligibility(self) -> None:
        with SQLiteRepository() as repository:
            spec, _source = seed_catalog(repository)
            version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )
            fixture_spec = replace(
                spec,
                configuration={**spec.configuration, "fixture_only": True},
            )
            fixture_version = replace(
                version, verification_status="simulated_fixture"
            )
            repository._connection.execute(  # noqa: SLF001
                "UPDATE projection_specs SET payload_json = ? WHERE projection_id = ?",
                (canonical_json(fixture_spec.to_dict()), spec.projection_id),
            )
            repository._connection.execute(  # noqa: SLF001
                "UPDATE projection_versions SET payload_json = ? WHERE version_id = ?",
                (canonical_json(fixture_version.to_dict()), version.version_id),
            )

            with self.assertRaisesRegex(ContractError, "non-fixture"):
                repository.verify_integrity()

        activation_cases = (
            ("activate", "projection-v1", "already current"),
            ("rollback", "projection-v2", "never previously active"),
        )
        for action, target_version_id, message in activation_cases:
            with self.subTest(action=action), SQLiteRepository() as repository:
                seed_catalog(repository)
                first = complete_attempt(
                    repository,
                    attempt_id="attempt-1",
                    source_version_id="source-v1",
                    idempotency_key="job-1",
                    receipt_id="receipt-1",
                    version_id="projection-v1",
                )
                second = complete_second_generation(repository)
                repository.activate_version(
                    "projection-1",
                    first.version_id,
                    activation_id="activation-1",
                    actor_id="reviewer@example.com",
                    reason="initial reviewed publication",
                    activated_at=LATER,
                )
                target = first if target_version_id == first.version_id else second
                forged = ProjectionActivation(
                    activation_id="activation-forged",
                    series_id="projection-1",
                    projection_id=target.projection_id,
                    version_id=target.version_id,
                    previous_version_id=first.version_id,
                    activated_at=LATER,
                    actor_id="reviewer@example.com",
                    reason="adversarial integrity probe",
                    action=action,
                )
                repository._connection.execute(  # noqa: SLF001
                    """
                    INSERT INTO projection_activations(
                        activation_id, series_id, projection_id, version_id,
                        previous_version_id, action, activation_scope, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        forged.activation_id,
                        forged.series_id,
                        forged.projection_id,
                        forged.version_id,
                        forged.previous_version_id,
                        forged.action,
                        forged.activation_scope,
                        canonical_json(forged.to_dict()),
                    ),
                )

                with self.assertRaisesRegex(ContractError, message):
                    repository.verify_integrity()

    def test_immutable_records_are_idempotent_but_conflicts_are_rejected(self) -> None:
        with SQLiteRepository() as repository:
            spec, _ = seed_catalog(repository)
            self.assertEqual(repository.add_projection_spec(spec), spec)
            with self.assertRaisesRegex(ContractError, "immutable"):
                repository.add_projection_spec(replace(spec, region="eu-west1"))

            same_request_new_generated_id = replace(
                requested_attempt(), attempt_id="attempt-retry", started_at=LATER
            )
            original = repository.start_projection_attempt(requested_attempt())
            self.assertEqual(
                repository.start_projection_attempt(same_request_new_generated_id), original
            )
            with self.assertRaisesRegex(ContractError, "idempotency_key"):
                repository.start_projection_attempt(
                    replace(
                        requested_attempt(attempt_id="other"),
                        source_version_id="unrelated-version",
                    )
                )

    def test_attempt_failure_is_terminal_and_history_is_append_only(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.start_projection_attempt(requested_attempt())
            failed = repository.transition_projection_attempt(
                "attempt-1",
                "failed",
                at=LATER,
                failure_code="plan_invalid",
                failure_message="artifact verification failed",
            )

            self.assertEqual(failed.status, "failed")
            self.assertEqual(
                [item.status for item in repository.projection_attempt_history("attempt-1")],
                ["requested", "failed"],
            )
            self.assertEqual(
                repository.transition_projection_attempt(
                    "attempt-1",
                    "failed",
                    failure_code="plan_invalid",
                    failure_message="artifact verification failed",
                ),
                failed,
            )
            with self.assertRaisesRegex(ContractError, "cannot transition"):
                repository.transition_projection_attempt(
                    "attempt-1",
                    "planned",
                    plan_id="plan-1",
                    artifact_hash=DIGEST,
                )
            with self.assertRaisesRegex(ContractError, "applying"):
                repository.append_receipt(receipt_record("attempt-1", "receipt-1"))

    def test_receipt_and_projection_histories_are_append_only(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            first = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )

            self.assertEqual(repository.projection_history("projection-1"), (first,))
            self.assertEqual(
                [receipt.receipt_id for receipt in repository.receipt_history("projection-1-g1")],
                [first.receipt_id],
            )
            self.assertEqual(repository.add_projection_version(first), first)
            with self.assertRaisesRegex(ContractError, "immutable"):
                repository.add_projection_version(
                    replace(first, eligibility="ineligible", eligibility_reason="review rejected")
                )

    def test_activation_and_rollback_append_events_without_rewriting_versions(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            first = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )
            source_v2 = SourceVersion(
                version_id="source-v2",
                asset_id="crm-customers",
                observed_at=LATER,
                content_hash="b" * 64,
                durable_uri="file:///snapshots/crm-v2.parquet",
                coverage=coverage("snapshot-2"),
                reproducibility="immutable",
                acquisition_run_id="fixture-load-v2",
                predecessor_version_id="source-v1",
            )
            repository.add_source_version(source_v2)
            repository.add_projection_spec(
                ProjectionSpec(
                    projection_id="projection-1-g2",
                    series_id="projection-1",
                    asset_id="crm-customers",
                    source_version_id="source-v2",
                    connection_id="search-primary",
                    region="us-central1",
                    namespace="crm-customers-g2",
                    created_at=LATER,
                    generation=2,
                    configuration={
                        "fixture_only": False,
                        "expected_receipt_artifact_hash": DIGEST,
                        "expected_receipt_source": SOURCE_CONTRACT,
                        "expected_receipt_source_kind": "website",
                        "expected_receipt_site_id": "crm-customers",
                        "embedding": EMBEDDING_CONFIGURATION,
                        "ranking": RANKING_CONFIGURATION,
                    },
                )
            )
            second = complete_attempt(
                repository,
                attempt_id="attempt-2",
                source_version_id="source-v2",
                idempotency_key="job-2",
                receipt_id="receipt-2",
                version_id="projection-v2",
                projection_id="projection-1-g2",
                namespace="crm-customers-g2",
                started_at=LATER,
            )

            first_activation = repository.activate_version(
                "projection-1",
                first.version_id,
                activation_id="activation-1",
                actor_id="reviewer@example.com",
                reason="initial reviewed publication",
                activated_at=LATER,
            )
            repository.activate_version(
                "projection-1",
                second.version_id,
                activation_id="activation-2",
                actor_id="reviewer@example.com",
                reason="publish reviewed successor",
                activated_at=LATER,
            )
            rollback = repository.rollback(
                "projection-1",
                first.version_id,
                activation_id="activation-3",
                actor_id="reviewer@example.com",
                reason="successor validation regressed",
                activated_at=LATER,
            )

            self.assertEqual(first_activation.previous_version_id, None)
            self.assertEqual(
                repository.activate_version(
                    "projection-1",
                    first.version_id,
                    activation_id="activation-1",
                    actor_id="reviewer@example.com",
                    reason="initial reviewed publication",
                    activated_at=LATER,
                ),
                first_activation,
            )
            self.assertEqual(
                repository.rollback(
                    "projection-1",
                    first.version_id,
                    activation_id="activation-3",
                    actor_id="reviewer@example.com",
                    reason="successor validation regressed",
                    activated_at=LATER,
                ),
                rollback,
            )
            self.assertEqual(rollback.action, "rollback")
            self.assertEqual(repository.active_projection_version("projection-1"), first)
            self.assertEqual(
                [event.version_id for event in repository.activation_history("projection-1")],
                ["projection-v1", "projection-v2", "projection-v1"],
            )
            self.assertEqual(repository.projection_history("projection-1"), (first, second))

    def test_relationship_failure_rolls_back_without_partial_history(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            with self.assertRaisesRegex(ContractError, "must exist"):
                repository.start_projection_attempt(
                    replace(requested_attempt(), source_version_id="missing")
                )
            self.assertIsNone(repository.get_projection_attempt("attempt-1"))

            pending = ProjectionVersion(
                version_id="pending-version",
                projection_id="projection-1-g1",
                source_version_id="source-v1",
                attempt_id="missing-attempt",
                receipt_id="missing-receipt",
                created_at=NOW,
                coverage=coverage(),
                eligibility="eligible",
            )
            with self.assertRaisesRegex(ContractError, "succeeded attempt"):
                repository.add_projection_version(pending)
            self.assertEqual(repository.projection_history("projection-1"), ())

    def test_ineligible_projection_cannot_be_activated(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
                eligibility="ineligible",
                eligibility_reason="coverage rejected",
            )
            self.assertFalse(version.may_activate)
            with self.assertRaisesRegex(ContractError, "eligible"):
                repository.activate_version(
                    "projection-1",
                    version.version_id,
                    activation_id="activation-1",
                    actor_id="reviewer@example.com",
                    reason="must not be accepted",
                    activated_at=LATER,
                )

    def test_receipt_must_match_exact_plan_and_artifact(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.start_projection_attempt(requested_attempt())
            repository.transition_projection_attempt(
                "attempt-1",
                "planned",
                at=LATER,
                plan_id="plan-attempt-1",
                artifact_hash=DIGEST,
            )
            repository.transition_projection_attempt("attempt-1", "applying", at=LATER)
            template = receipt_record("attempt-1", "receipt-1")
            raw = template.payload
            raw["plan_id"] = "different-plan"
            normalized = IndexReceipt.from_buoy_apply(
                raw, connection_id="search-primary"
            )
            bad = ReceiptRecord.from_index_receipt(
                projection_id="projection-1-g1",
                attempt_id="attempt-1",
                receipt=normalized,
                recorded_at=LATER,
                raw_payload=raw,
            )

            with self.assertRaisesRegex(ContractError, "plan_id"):
                repository.append_receipt(bad)

    def test_prefixed_plan_artifact_hash_matches_bare_receipt_hash(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.start_projection_attempt(requested_attempt())
            planned = repository.transition_projection_attempt(
                "attempt-1",
                "planned",
                at=LATER,
                plan_id="plan-attempt-1",
                artifact_hash=f"sha256:{DIGEST}",
            )
            repository.transition_projection_attempt("attempt-1", "applying", at=LATER)
            receipt = receipt_record("attempt-1", "receipt-1")

            self.assertEqual(planned.artifact_hash, DIGEST)
            self.assertEqual(repository.append_receipt(receipt), receipt)

    def test_receipt_must_match_the_source_bound_projection_spec(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.start_projection_attempt(requested_attempt())
            repository.transition_projection_attempt(
                "attempt-1",
                "planned",
                at=LATER,
                plan_id="plan-attempt-1",
                artifact_hash=DIGEST,
            )
            repository.transition_projection_attempt("attempt-1", "applying", at=LATER)
            template = receipt_record("attempt-1", "receipt-1")
            raw = template.payload
            raw["source"] = {
                **SOURCE_CONTRACT,
                "uri": "https://example.com/a-different-source",
            }
            normalized = IndexReceipt.from_buoy_apply(
                raw, connection_id="search-primary"
            )
            bad = ReceiptRecord.from_index_receipt(
                projection_id="projection-1-g1",
                attempt_id="attempt-1",
                receipt=normalized,
                recorded_at=LATER,
                raw_payload=raw,
            )

            with self.assertRaisesRegex(ContractError, "receipt source"):
                repository.append_receipt(bad)

            raw = template.payload
            raw["site_id"] = "unrelated-site"
            normalized = IndexReceipt.from_buoy_apply(
                raw, connection_id="search-primary"
            )
            wrong_site = ReceiptRecord.from_index_receipt(
                projection_id="projection-1-g1",
                attempt_id="attempt-1",
                receipt=normalized,
                recorded_at=LATER,
                raw_payload=raw,
            )
            with self.assertRaisesRegex(ContractError, "site_id"):
                repository.append_receipt(wrong_site)

            for field, replacement, message in (
                ("embedding_model", "different-model", "embedding"),
                (
                    "ranking",
                    {
                        "ranking_mode": "chunk",
                        "ranking_profile": "none",
                        "ranking_pool": 20,
                        "ranking_aggregation": "max",
                    },
                    "ranking",
                ),
            ):
                raw = template.payload
                raw[field] = replacement
                normalized = IndexReceipt.from_buoy_apply(
                    raw, connection_id="search-primary"
                )
                mismatched = ReceiptRecord.from_index_receipt(
                    projection_id="projection-1-g1",
                    attempt_id="attempt-1",
                    receipt=normalized,
                    recorded_at=LATER,
                    raw_payload=raw,
                )
                with self.subTest(field=field), self.assertRaisesRegex(
                    ContractError, message
                ):
                    repository.append_receipt(mismatched)

    def test_lifecycle_timestamps_must_be_causally_ordered(self) -> None:
        with SQLiteRepository() as repository:
            _spec, source = seed_catalog(repository)
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.add_source_version(
                    SourceVersion(
                        version_id="source-regressive",
                        asset_id=source.asset_id,
                        observed_at=EARLIER,
                        content_hash="b" * 64,
                        durable_uri="file:///snapshots/crm-regressive.parquet",
                        coverage=coverage("regressive"),
                        reproducibility="immutable",
                        acquisition_run_id="fixture-regressive",
                        predecessor_version_id=source.version_id,
                    )
                )

        with SQLiteRepository() as repository:
            spec, source = seed_catalog(repository)
            later_source = SourceVersion(
                version_id="source-later",
                asset_id=source.asset_id,
                observed_at=LATER,
                content_hash="b" * 64,
                durable_uri="file:///snapshots/crm-later.parquet",
                coverage=coverage("later"),
                reproducibility="immutable",
                acquisition_run_id="fixture-later",
                predecessor_version_id=source.version_id,
            )
            repository.add_source_version(later_source)
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.add_projection_spec(
                    replace(
                        spec,
                        projection_id="projection-1-g2",
                        source_version_id=later_source.version_id,
                        namespace="crm-customers-g2",
                        generation=2,
                        created_at=NOW,
                    )
                )

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.start_projection_attempt(
                    replace(requested_attempt(), started_at=EARLIER)
                )

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.start_projection_attempt(requested_attempt())
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.transition_projection_attempt(
                    "attempt-1",
                    "planned",
                    at=EARLIER,
                    plan_id="plan-attempt-1",
                    artifact_hash=DIGEST,
                )

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.start_projection_attempt(requested_attempt())
            repository.transition_projection_attempt(
                "attempt-1",
                "planned",
                at=NOW,
                plan_id="plan-attempt-1",
                artifact_hash=DIGEST,
            )
            repository.transition_projection_attempt("attempt-1", "applying", at=LATER)
            early_receipt = replace(
                receipt_record("attempt-1", "receipt-1"), recorded_at=NOW
            )
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.append_receipt(early_receipt)

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.start_projection_attempt(requested_attempt())
            repository.transition_projection_attempt(
                "attempt-1",
                "planned",
                at=NOW,
                plan_id="plan-attempt-1",
                artifact_hash=DIGEST,
            )
            repository.transition_projection_attempt("attempt-1", "applying", at=NOW)
            receipt = receipt_record("attempt-1", "receipt-1")
            repository.append_receipt(receipt)
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.transition_projection_attempt(
                    "attempt-1",
                    "succeeded",
                    at=NOW,
                    receipt_id=receipt.receipt_id,
                )

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
                independently_verify=False,
            )
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.add_projection_version(
                    replace(version, version_id="projection-too-early", created_at=NOW)
                )
            receipt = repository.get_receipt(version.receipt_id)
            assert receipt is not None
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.record_projection_verification(
                    ProjectionVerification(
                        verification_id="verification-too-early",
                        version_id=version.version_id,
                        receipt_id=receipt.receipt_id,
                        outcome="verified",
                        verified_at=NOW,
                        verifier_id="independent-verifier",
                        method="receipt_schema_v1_and_source_binding",
                        evidence_hash=receipt.payload_sha256,
                        rationale="Timestamp must follow the immutable projection.",
                    )
                )

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )
            with self.assertRaisesRegex(ContractError, "cannot precede"):
                repository.activate_version(
                    "projection-1",
                    version.version_id,
                    activation_id="activation-too-early",
                    actor_id="reviewer@example.com",
                    reason="timestamp must follow verification",
                    activated_at=NOW,
                )

    def test_projection_generation_binds_one_exact_source_version(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.add_source_version(
                SourceVersion(
                    version_id="source-v2",
                    asset_id="crm-customers",
                    observed_at=LATER,
                    content_hash="b" * 64,
                    durable_uri="file:///snapshots/crm-v2.parquet",
                    coverage=coverage("snapshot-2"),
                    reproducibility="immutable",
                    acquisition_run_id="fixture-load-v2",
                    predecessor_version_id="source-v1",
                )
            )

            with self.assertRaisesRegex(ContractError, "exact source version"):
                repository.start_projection_attempt(
                    requested_attempt(source_version_id="source-v2")
                )

    def test_projection_series_cannot_switch_source_assets(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            repository.add_source_asset(
                SourceAsset(
                    asset_id="crm-orders",
                    system_id="crm",
                    name="Orders",
                    asset_kind="relation",
                    canonical_uri="urn:kite:crm:orders",
                    disposition="registered",
                    disposition_rationale="Approved test source",
                    authority_scope="Order records",
                    created_at=NOW,
                )
            )
            repository.add_source_version(
                SourceVersion(
                    version_id="orders-v1",
                    asset_id="crm-orders",
                    observed_at=NOW,
                    content_hash="b" * 64,
                    durable_uri="file:///snapshots/orders-v1.parquet",
                    coverage=coverage("orders-v1"),
                    reproducibility="immutable",
                    acquisition_run_id="fixture-orders-v1",
                )
            )
            with self.assertRaisesRegex(ContractError, "one source asset"):
                repository.add_projection_spec(
                    ProjectionSpec(
                        projection_id="projection-1-g2",
                        series_id="projection-1",
                        asset_id="crm-orders",
                        source_version_id="orders-v1",
                        connection_id="search-primary",
                        region="us-central1",
                        namespace="crm-orders-g2",
                        created_at=LATER,
                        generation=2,
                        configuration={
                            "fixture_only": False,
                            "expected_receipt_artifact_hash": DIGEST,
                            "expected_receipt_source": SOURCE_CONTRACT,
                            "expected_receipt_source_kind": "website",
                            "expected_receipt_site_id": "crm-customers",
                            "embedding": EMBEDDING_CONFIGURATION,
                            "ranking": RANKING_CONFIGURATION,
                        },
                    )
                )

    def test_simulated_projection_can_activate_only_for_local_evaluation(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository, fixture_only=True)
            version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
                verification_status="simulated_fixture",
                independently_verify=False,
            )
            with self.assertRaisesRegex(ContractError, "verified"):
                repository.activate_version(
                    "projection-1",
                    version.version_id,
                    activation_id="activation-production",
                    actor_id="reviewer@example.com",
                    reason="must not enter production",
                    activated_at=LATER,
                )
            local = repository.activate_version(
                "projection-1",
                version.version_id,
                activation_id="activation-local",
                actor_id="reviewer@example.com",
                reason="bounded local fixture only",
                activated_at=LATER,
                activation_scope="local_evaluation",
            )
            self.assertEqual(local.activation_scope, "local_evaluation")

    def test_fixture_only_spec_cannot_be_relabelled_for_verification(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository, fixture_only=True)
            with self.assertRaisesRegex(ContractError, "fixture-only"):
                complete_attempt(
                    repository,
                    attempt_id="attempt-1",
                    source_version_id="source-v1",
                    idempotency_key="job-1",
                    receipt_id="receipt-1",
                    version_id="projection-v1",
                    verification_status="applied_unverified",
                    independently_verify=False,
                )

    def test_verification_is_independent_and_quarantine_is_terminal(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            unverified = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
                independently_verify=False,
            )
            with self.assertRaisesRegex(ContractError, "verified"):
                repository.activate_version(
                    "projection-1",
                    unverified.version_id,
                    activation_id="activation-unverified",
                    actor_id="reviewer@example.com",
                    reason="must remain inactive",
                    activated_at=LATER,
                )
            self.assertFalse(
                repository.projection_may_activate(unverified.version_id)
            )
            receipt = repository.get_receipt(unverified.receipt_id)
            assert receipt is not None
            verification = ProjectionVerification(
                verification_id="verification-1",
                version_id=unverified.version_id,
                receipt_id=receipt.receipt_id,
                outcome="verified",
                verified_at=LATER,
                verifier_id="independent-verifier",
                method="receipt_schema_v1_and_source_binding",
                evidence_hash=receipt.payload_sha256,
                rationale="All exact bindings passed.",
            )
            self.assertEqual(
                repository.record_projection_verification(verification), verification
            )
            self.assertTrue(repository.projection_may_activate(unverified.version_id))
            self.assertEqual(
                repository.record_projection_verification(verification), verification
            )
            activated = repository.activate_version(
                "projection-1",
                unverified.version_id,
                activation_id="activation-verified",
                actor_id="reviewer@example.com",
                reason="independent verification is present",
                activated_at=LATER,
            )
            self.assertEqual(activated.version_id, unverified.version_id)

        with SQLiteRepository() as repository:
            seed_catalog(repository)
            quarantined = complete_attempt(
                repository,
                attempt_id="attempt-2",
                source_version_id="source-v1",
                idempotency_key="job-2",
                receipt_id="receipt-2",
                version_id="projection-v2",
                independently_verify=False,
            )
            receipt = repository.get_receipt(quarantined.receipt_id)
            assert receipt is not None
            repository.record_projection_verification(
                ProjectionVerification(
                    verification_id="verification-quarantine",
                    version_id=quarantined.version_id,
                    receipt_id=receipt.receipt_id,
                    outcome="quarantined",
                    verified_at=LATER,
                    verifier_id="independent-verifier",
                    method="receipt_schema_v1_and_source_binding",
                    evidence_hash=receipt.payload_sha256,
                    rationale="Verification did not establish a safe projection.",
                )
            )
            with self.assertRaisesRegex(ContractError, "verified"):
                repository.activate_version(
                    "projection-1",
                    quarantined.version_id,
                    activation_id="activation-quarantined",
                    actor_id="reviewer@example.com",
                    reason="must remain inactive",
                    activated_at=LATER,
                )
            with self.assertRaisesRegex(ContractError, "uniqueness"):
                repository.record_projection_verification(
                    ProjectionVerification(
                        verification_id="verification-retry-as-pass",
                        version_id=quarantined.version_id,
                        receipt_id=receipt.receipt_id,
                        outcome="verified",
                        verified_at=LATER,
                        verifier_id="independent-verifier",
                        method="receipt_schema_v1_and_source_binding",
                        evidence_hash=receipt.payload_sha256,
                        rationale="A new projection version is required instead.",
                    )
                )

    def test_activation_scopes_have_independent_current_versions(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            production_version = complete_attempt(
                repository,
                attempt_id="attempt-1",
                source_version_id="source-v1",
                idempotency_key="job-1",
                receipt_id="receipt-1",
                version_id="projection-v1",
            )
            repository.add_source_version(
                SourceVersion(
                    version_id="source-v2",
                    asset_id="crm-customers",
                    observed_at=LATER,
                    content_hash="b" * 64,
                    durable_uri="file:///snapshots/crm-v2.parquet",
                    coverage=coverage("snapshot-2"),
                    reproducibility="immutable",
                    acquisition_run_id="fixture-load-v2",
                    predecessor_version_id="source-v1",
                )
            )
            repository.add_projection_spec(
                ProjectionSpec(
                    projection_id="projection-1-g2",
                    series_id="projection-1",
                    asset_id="crm-customers",
                    source_version_id="source-v2",
                    connection_id="search-primary",
                    region="us-central1",
                    namespace="crm-customers-g2",
                    created_at=LATER,
                    generation=2,
                    configuration={
                        "fixture_only": False,
                        "expected_receipt_artifact_hash": DIGEST,
                        "expected_receipt_source": SOURCE_CONTRACT,
                        "expected_receipt_source_kind": "website",
                        "expected_receipt_site_id": "crm-customers",
                        "embedding": EMBEDDING_CONFIGURATION,
                        "ranking": RANKING_CONFIGURATION,
                    },
                )
            )
            local_version = complete_attempt(
                repository,
                attempt_id="attempt-2",
                source_version_id="source-v2",
                idempotency_key="job-2",
                receipt_id="receipt-2",
                version_id="projection-v2",
                projection_id="projection-1-g2",
                namespace="crm-customers-g2",
                started_at=LATER,
            )
            repository.activate_version(
                "projection-1",
                production_version.version_id,
                activation_id="activation-production",
                actor_id="reviewer@example.com",
                reason="production selection",
                activated_at=LATER,
            )
            repository.activate_version(
                "projection-1",
                local_version.version_id,
                activation_id="activation-local",
                actor_id="reviewer@example.com",
                reason="local selection",
                activated_at=LATER,
                activation_scope="local_evaluation",
            )

            self.assertEqual(
                repository.active_projection_version("projection-1"),
                production_version,
            )
            self.assertEqual(
                repository.active_projection_version(
                    "projection-1", "local_evaluation"
                ),
                local_version,
            )
            self.assertEqual(
                len(repository.activation_history("projection-1", "production")), 1
            )
            self.assertEqual(
                len(
                    repository.activation_history(
                        "projection-1", "local_evaluation"
                    )
                ),
                1,
            )

    def test_caller_cannot_assert_a_verified_projection_version(self) -> None:
        with SQLiteRepository() as repository:
            seed_catalog(repository)
            with self.assertRaisesRegex(ContractError, "verification_status"):
                complete_attempt(
                    repository,
                    attempt_id="attempt-1",
                    source_version_id="source-v1",
                    idempotency_key="job-1",
                    receipt_id="receipt-1",
                    version_id="projection-v1",
                    verification_status="verified",
                    independently_verify=False,
                )


if __name__ == "__main__":
    unittest.main()
