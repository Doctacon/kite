"""Transactional local persistence for Kite's provider-neutral source catalog."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import threading
from typing import Iterator, Protocol

from kite_context.models import ContractError
from kite_context.source_catalog import (
    ACTIVATION_SCOPES,
    FINAL_ATTEMPT_STATUSES,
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
    canonical_timestamp,
    transition_attempt,
    utc_now,
)


SCHEMA_VERSION = 2


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _require_not_before(
    candidate: str,
    floor: str,
    label: str,
) -> str:
    """Return a canonical timestamp after enforcing causal event order."""

    normalized_candidate = canonical_timestamp(candidate, label)
    normalized_floor = canonical_timestamp(floor, f"{label} lower bound")
    if _instant(normalized_candidate) < _instant(normalized_floor):
        raise ContractError(f"{label} cannot precede {normalized_floor}")
    return normalized_candidate


class SourceCatalogRepository(Protocol):
    """Persistence boundary for catalog, projection, and activation history."""

    def add_source_system(self, system: SourceSystem) -> SourceSystem: ...

    def add_source_asset(self, asset: SourceAsset) -> SourceAsset: ...

    def add_source_version(self, version: SourceVersion) -> SourceVersion: ...

    def add_projection_spec(self, spec: ProjectionSpec) -> ProjectionSpec: ...

    def projection_attempts(
        self, projection_id: str | None = None
    ) -> tuple[ProjectionAttempt, ...]: ...

    def start_projection_attempt(self, attempt: ProjectionAttempt) -> ProjectionAttempt: ...

    def transition_projection_attempt(
        self, attempt_id: str, status: str, **changes: object
    ) -> ProjectionAttempt: ...

    def append_receipt(self, receipt: ReceiptRecord) -> ReceiptRecord: ...

    def receipts(self, projection_id: str | None = None) -> tuple[ReceiptRecord, ...]: ...

    def add_projection_version(self, version: ProjectionVersion) -> ProjectionVersion: ...

    def projection_versions(
        self, projection_id: str | None = None
    ) -> tuple[ProjectionVersion, ...]: ...

    def record_projection_verification(
        self, verification: ProjectionVerification
    ) -> ProjectionVerification: ...

    def activate(self, activation: ProjectionActivation) -> ProjectionActivation: ...

    def rollback(
        self,
        series_id: str,
        version_id: str,
        *,
        activation_id: str,
        actor_id: str,
        reason: str,
        activated_at: str,
        activation_scope: str = "production",
    ) -> ProjectionActivation: ...


class SQLiteRepository:
    """SQLite implementation with immutable entities and append-only histories.

    A repository owns one connection so ``:memory:`` behaves normally.  Public
    writes use ``BEGIN IMMEDIATE`` and either commit all relationship and event
    changes or roll them all back.
    """

    def __init__(self, database: str | Path = ":memory:") -> None:
        self.database = str(database)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.database,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        try:
            self.initialize_schema()
            if self.database != ":memory:":
                try:
                    self._connection.execute("PRAGMA journal_mode = WAL")
                except sqlite3.OperationalError:
                    # WAL is an optimization, not part of catalog correctness.
                    # A concurrent opener may temporarily hold the mode lock.
                    pass
        except BaseException:
            self._connection.close()
            raise

    def __enter__(self) -> "SQLiteRepository":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @property
    def schema_version(self) -> int:
        with self._lock:
            row = self._connection.execute("PRAGMA user_version").fetchone()
            return int(row[0])

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except BaseException:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    def initialize_schema(self) -> None:
        """Apply ordered, transactional local schema migrations."""

        migrations = {1: self._migrate_v1, 2: self._migrate_v2}
        while True:
            with self._transaction() as connection:
                current = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if current > SCHEMA_VERSION:
                    raise ContractError(
                        f"database schema version {current} is newer than supported "
                        f"version {SCHEMA_VERSION}"
                    )
                if current == SCHEMA_VERSION:
                    return
                version = current + 1
                migration = migrations.get(version)
                if migration is None:  # pragma: no cover - protects future edits
                    raise ContractError(f"missing database migration {version}")
                migration(connection)
                connection.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (version, utc_now()),
                )
                connection.execute(f"PRAGMA user_version = {version}")

    @staticmethod
    def _migrate_v1(connection: sqlite3.Connection) -> None:
        statements = (
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE source_systems (
                system_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE source_assets (
                asset_id TEXT PRIMARY KEY,
                system_id TEXT NOT NULL REFERENCES source_systems(system_id),
                payload_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE source_versions (
                version_id TEXT PRIMARY KEY,
                asset_id TEXT NOT NULL REFERENCES source_assets(asset_id),
                predecessor_version_id TEXT REFERENCES source_versions(version_id),
                payload_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE projection_specs (
                projection_id TEXT PRIMARY KEY,
                series_id TEXT NOT NULL,
                asset_id TEXT NOT NULL REFERENCES source_assets(asset_id),
                source_version_id TEXT NOT NULL REFERENCES source_versions(version_id),
                target_kind TEXT NOT NULL,
                connection_id TEXT NOT NULL,
                region TEXT NOT NULL,
                namespace TEXT NOT NULL,
                generation INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(series_id, generation),
                UNIQUE(target_kind, connection_id, region, namespace)
            )
            """,
            """
            CREATE TABLE projection_attempts (
                attempt_id TEXT PRIMARY KEY,
                projection_id TEXT NOT NULL REFERENCES projection_specs(projection_id),
                source_version_id TEXT NOT NULL REFERENCES source_versions(version_id),
                idempotency_key TEXT NOT NULL,
                status TEXT NOT NULL,
                revision INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(projection_id, idempotency_key)
            )
            """,
            """
            CREATE TABLE projection_attempt_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                attempt_id TEXT NOT NULL REFERENCES projection_attempts(attempt_id),
                revision INTEGER NOT NULL,
                from_status TEXT,
                to_status TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(attempt_id, revision)
            )
            """,
            """
            CREATE TABLE receipts (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                receipt_id TEXT NOT NULL UNIQUE,
                projection_id TEXT NOT NULL REFERENCES projection_specs(projection_id),
                attempt_id TEXT NOT NULL UNIQUE REFERENCES projection_attempts(attempt_id),
                payload_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE projection_versions (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                version_id TEXT NOT NULL UNIQUE,
                projection_id TEXT NOT NULL REFERENCES projection_specs(projection_id),
                source_version_id TEXT NOT NULL REFERENCES source_versions(version_id),
                attempt_id TEXT NOT NULL UNIQUE REFERENCES projection_attempts(attempt_id),
                receipt_id TEXT NOT NULL UNIQUE REFERENCES receipts(receipt_id),
                payload_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE projection_verifications (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                verification_id TEXT NOT NULL UNIQUE,
                version_id TEXT NOT NULL UNIQUE REFERENCES projection_versions(version_id),
                receipt_id TEXT NOT NULL REFERENCES receipts(receipt_id),
                outcome TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE projection_activations (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                activation_id TEXT NOT NULL UNIQUE,
                series_id TEXT NOT NULL,
                projection_id TEXT NOT NULL REFERENCES projection_specs(projection_id),
                version_id TEXT NOT NULL REFERENCES projection_versions(version_id),
                previous_version_id TEXT REFERENCES projection_versions(version_id),
                action TEXT NOT NULL,
                activation_scope TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """,
            "CREATE INDEX source_assets_by_system ON source_assets(system_id, asset_id)",
            "CREATE INDEX source_versions_by_asset ON source_versions(asset_id)",
            "CREATE INDEX attempts_by_projection ON projection_attempts(projection_id)",
            "CREATE INDEX receipts_by_projection ON receipts(projection_id, sequence)",
            "CREATE INDEX versions_by_projection ON projection_versions(projection_id, sequence)",
            "CREATE INDEX verifications_by_outcome ON projection_verifications(outcome, sequence)",
            "CREATE INDEX specs_by_series ON projection_specs(series_id, generation)",
            "CREATE INDEX activations_by_series_scope ON projection_activations(series_id, activation_scope, sequence)",
        )
        for statement in statements:
            connection.execute(statement)

    @staticmethod
    def _migrate_v2(connection: sqlite3.Connection) -> None:
        """Upgrade only an empty development-v1 projection lifecycle."""

        required_v1_columns = {
            "schema_migrations": {"version", "applied_at"},
            "source_systems": {"system_id", "payload_json"},
            "source_assets": {"asset_id", "system_id", "payload_json"},
            "source_versions": {
                "version_id",
                "asset_id",
                "predecessor_version_id",
                "payload_json",
            },
            "projection_specs": {
                "projection_id",
                "series_id",
                "asset_id",
                "source_version_id",
                "target_kind",
                "connection_id",
                "region",
                "namespace",
                "generation",
                "payload_json",
            },
            "projection_attempts": {
                "attempt_id",
                "projection_id",
                "source_version_id",
                "idempotency_key",
                "status",
                "revision",
                "payload_json",
            },
            "projection_attempt_events": {
                "sequence",
                "attempt_id",
                "revision",
                "from_status",
                "to_status",
                "occurred_at",
                "payload_json",
            },
            "receipts": {
                "sequence",
                "receipt_id",
                "projection_id",
                "attempt_id",
                "payload_json",
            },
            "projection_versions": {
                "sequence",
                "version_id",
                "projection_id",
                "source_version_id",
                "attempt_id",
                "receipt_id",
                "payload_json",
            },
            "projection_activations": {
                "sequence",
                "activation_id",
                "series_id",
                "projection_id",
                "version_id",
                "previous_version_id",
                "action",
                "payload_json",
            },
        }
        tables = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing_tables = set(required_v1_columns) - tables
        malformed_tables = {
            table
            for table, required_columns in required_v1_columns.items()
            if table in tables
            and not required_columns.issubset(
                {
                    str(row["name"])
                    for row in connection.execute(
                        f"PRAGMA table_info({table})"
                    ).fetchall()
                }
            )
        }
        if "projection_verifications" in tables:
            verification_columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(projection_verifications)"
                ).fetchall()
            }
            if not {
                "sequence",
                "verification_id",
                "version_id",
                "receipt_id",
                "outcome",
                "payload_json",
            }.issubset(verification_columns):
                malformed_tables.add("projection_verifications")

        required_v1_constraints = {
            "schema_migrations": (
                ("version",),
                {"applied_at"},
                set(),
                set(),
            ),
            "source_systems": (
                ("system_id",),
                {"payload_json"},
                set(),
                set(),
            ),
            "source_assets": (
                ("asset_id",),
                {"system_id", "payload_json"},
                set(),
                {("system_id", "source_systems", "system_id")},
            ),
            "source_versions": (
                ("version_id",),
                {"asset_id", "payload_json"},
                set(),
                {
                    ("asset_id", "source_assets", "asset_id"),
                    ("predecessor_version_id", "source_versions", "version_id"),
                },
            ),
            "projection_specs": (
                ("projection_id",),
                {
                    "series_id",
                    "asset_id",
                    "source_version_id",
                    "target_kind",
                    "connection_id",
                    "region",
                    "namespace",
                    "generation",
                    "payload_json",
                },
                {
                    ("series_id", "generation"),
                    ("target_kind", "connection_id", "region", "namespace"),
                },
                {
                    ("asset_id", "source_assets", "asset_id"),
                    ("source_version_id", "source_versions", "version_id"),
                },
            ),
            "projection_attempts": (
                ("attempt_id",),
                {
                    "projection_id",
                    "source_version_id",
                    "idempotency_key",
                    "status",
                    "revision",
                    "payload_json",
                },
                {("projection_id", "idempotency_key")},
                {
                    ("projection_id", "projection_specs", "projection_id"),
                    ("source_version_id", "source_versions", "version_id"),
                },
            ),
            "projection_attempt_events": (
                ("sequence",),
                {
                    "attempt_id",
                    "revision",
                    "to_status",
                    "occurred_at",
                    "payload_json",
                },
                {("attempt_id", "revision")},
                {("attempt_id", "projection_attempts", "attempt_id")},
            ),
            "receipts": (
                ("sequence",),
                {"receipt_id", "projection_id", "attempt_id", "payload_json"},
                {("receipt_id",), ("attempt_id",)},
                {
                    ("projection_id", "projection_specs", "projection_id"),
                    ("attempt_id", "projection_attempts", "attempt_id"),
                },
            ),
            "projection_versions": (
                ("sequence",),
                {
                    "version_id",
                    "projection_id",
                    "source_version_id",
                    "attempt_id",
                    "receipt_id",
                    "payload_json",
                },
                {("version_id",), ("attempt_id",), ("receipt_id",)},
                {
                    ("projection_id", "projection_specs", "projection_id"),
                    ("source_version_id", "source_versions", "version_id"),
                    ("attempt_id", "projection_attempts", "attempt_id"),
                    ("receipt_id", "receipts", "receipt_id"),
                },
            ),
            "projection_activations": (
                ("sequence",),
                {
                    "activation_id",
                    "series_id",
                    "projection_id",
                    "version_id",
                    "action",
                    "payload_json",
                },
                {("activation_id",)},
                {
                    ("projection_id", "projection_specs", "projection_id"),
                    ("version_id", "projection_versions", "version_id"),
                    (
                        "previous_version_id",
                        "projection_versions",
                        "version_id",
                    ),
                },
            ),
        }
        if "projection_verifications" in tables:
            required_v1_constraints["projection_verifications"] = (
                ("sequence",),
                {
                    "verification_id",
                    "version_id",
                    "receipt_id",
                    "outcome",
                    "payload_json",
                },
                {("verification_id",), ("version_id",)},
                {
                    ("version_id", "projection_versions", "version_id"),
                    ("receipt_id", "receipts", "receipt_id"),
                },
            )

        for table, (
            required_primary_key,
            required_not_null,
            required_unique,
            required_foreign_keys,
        ) in required_v1_constraints.items():
            table_info = connection.execute(f"PRAGMA table_info({table})").fetchall()
            primary_key = tuple(
                str(row["name"])
                for row in sorted(table_info, key=lambda row: int(row["pk"]))
                if int(row["pk"])
            )
            not_null = {
                str(row["name"]) for row in table_info if int(row["notnull"])
            }
            unique_groups = {
                tuple(
                    str(column["name"])
                    for column in connection.execute(
                        f"PRAGMA index_info({row['name']})"
                    ).fetchall()
                )
                for row in connection.execute(
                    f"PRAGMA index_list({table})"
                ).fetchall()
                if int(row["unique"])
            }
            foreign_keys = {
                (str(row["from"]), str(row["table"]), str(row["to"]))
                for row in connection.execute(
                    f"PRAGMA foreign_key_list({table})"
                ).fetchall()
            }
            if (
                primary_key != required_primary_key
                or not required_not_null.issubset(not_null)
                or not required_unique.issubset(unique_groups)
                or not required_foreign_keys.issubset(foreign_keys)
            ):
                malformed_tables.add(table)
        activation_column_info = connection.execute(
            "PRAGMA table_info(projection_activations)"
        ).fetchall()
        activation_column_names = {
            str(row["name"]) for row in activation_column_info
        }
        activation_not_null = {
            str(row["name"])
            for row in activation_column_info
            if int(row["notnull"])
        }
        if (
            "activation_scope" in activation_column_names
            and "activation_scope" not in activation_not_null
        ):
            malformed_tables.add("projection_activations")
        migration_versions = (
            tuple(
                int(row[0])
                for row in connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()
            )
            if "schema_migrations" in tables
            and "schema_migrations" not in malformed_tables
            else ()
        )
        if missing_tables or malformed_tables or migration_versions != (1,):
            raise ContractError(
                "schema-v1 catalog fingerprint is incomplete or malformed; a local "
                "catalog rebuild is required before schema v2"
            )

        populated_lifecycle = tuple(
            table
            for table in (
                "projection_specs",
                "projection_attempts",
                "projection_attempt_events",
                "receipts",
                "projection_versions",
                "projection_verifications",
                "projection_activations",
            )
            if table in tables
            and int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        )
        if populated_lifecycle:
            raise ContractError(
                "populated schema-v1 projection lifecycle data requires a local "
                "catalog rebuild before schema v2; Kite will not reinterpret legacy "
                "verification or activation state"
            )

        activation_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(projection_activations)"
            ).fetchall()
        }
        if "activation_scope" not in activation_columns:
            connection.execute(
                """
                ALTER TABLE projection_activations
                ADD COLUMN activation_scope TEXT NOT NULL DEFAULT 'production'
                """
            )
        if "projection_verifications" not in tables:
            connection.execute(
                """
                CREATE TABLE projection_verifications (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    verification_id TEXT NOT NULL UNIQUE,
                    version_id TEXT NOT NULL UNIQUE REFERENCES projection_versions(version_id),
                    receipt_id TEXT NOT NULL REFERENCES receipts(receipt_id),
                    outcome TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS verifications_by_outcome
            ON projection_verifications(outcome, sequence)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS activations_by_series_scope
            ON projection_activations(series_id, activation_scope, sequence)
            """
        )

    @staticmethod
    def _payload(record: object) -> str:
        to_dict = getattr(record, "to_dict", None)
        if to_dict is None:
            raise TypeError("repository records must provide to_dict()")
        return canonical_json(to_dict())

    @classmethod
    def _integrity_record(
        cls,
        row: sqlite3.Row,
        record_type: type[object],
        label: str,
    ) -> object:
        """Decode one immutable payload and require its canonical byte form."""

        raw_payload = row["payload_json"]
        if not isinstance(raw_payload, str):
            raise ContractError(
                f"catalog integrity check failed: {label} payload is not text"
            )
        try:
            decoded = json.loads(raw_payload)
            if not isinstance(decoded, dict):
                raise ContractError(
                    f"catalog integrity check failed: {label} payload is not an object"
                )
            record = record_type.from_dict(decoded)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ContractError(
                f"catalog integrity check failed: {label} payload is invalid"
            ) from exc
        if raw_payload != cls._payload(record):
            raise ContractError(
                f"catalog integrity check failed: {label} payload is not canonical"
            )
        return record

    @staticmethod
    def _integrity_columns(
        row: sqlite3.Row,
        expected: dict[str, object],
        label: str,
    ) -> None:
        """Require duplicated relational/index columns to equal the payload."""

        for column, value in expected.items():
            if row[column] != value:
                raise ContractError(
                    "catalog integrity check failed: "
                    f"{label}.{column} contradicts its immutable payload"
                )

    def verify_integrity(self) -> None:
        """Audit the complete local catalog without changing repository state.

        SQLite foreign keys protect normal writes, while the duplicated columns
        make relationship queries efficient.  This audit closes the remaining
        trust gap for portable exports by proving that every duplicated column
        still agrees exactly with its canonical immutable JSON payload.  It also
        verifies the complete attempt-event revision chain.
        """

        with self._lock:
            connection = self._connection
            started_transaction = False
            try:
                connection.execute("BEGIN")
                started_transaction = True
                quick_check = tuple(
                    str(row[0])
                    for row in connection.execute("PRAGMA quick_check").fetchall()
                )
                if quick_check != ("ok",):
                    raise ContractError(
                        "catalog integrity check failed: SQLite quick_check reported "
                        + "; ".join(quick_check)
                    )
                foreign_key_failures = connection.execute(
                    "PRAGMA foreign_key_check"
                ).fetchall()
                if foreign_key_failures:
                    first = foreign_key_failures[0]
                    raise ContractError(
                        "catalog integrity check failed: foreign-key violation in "
                        f"{first['table']} row {first['rowid']}"
                    )

                user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                migration_versions = tuple(
                    int(row[0])
                    for row in connection.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    ).fetchall()
                )
                expected_migrations = tuple(range(1, SCHEMA_VERSION + 1))
                if user_version != SCHEMA_VERSION or migration_versions != expected_migrations:
                    raise ContractError(
                        "catalog integrity check failed: schema version history is inconsistent"
                    )

                table_contracts: tuple[
                    tuple[str, type[object], tuple[tuple[str, str], ...]], ...
                ] = (
                    ("source_systems", SourceSystem, (("system_id", "system_id"),)),
                    (
                        "source_assets",
                        SourceAsset,
                        (("asset_id", "asset_id"), ("system_id", "system_id")),
                    ),
                    (
                        "source_versions",
                        SourceVersion,
                        (
                            ("version_id", "version_id"),
                            ("asset_id", "asset_id"),
                            ("predecessor_version_id", "predecessor_version_id"),
                        ),
                    ),
                    (
                        "projection_specs",
                        ProjectionSpec,
                        (
                            ("projection_id", "projection_id"),
                            ("series_id", "series_id"),
                            ("asset_id", "asset_id"),
                            ("source_version_id", "source_version_id"),
                            ("target_kind", "target_kind"),
                            ("connection_id", "connection_id"),
                            ("region", "region"),
                            ("namespace", "namespace"),
                            ("generation", "generation"),
                        ),
                    ),
                    (
                        "receipts",
                        ReceiptRecord,
                        (
                            ("receipt_id", "receipt_id"),
                            ("projection_id", "projection_id"),
                            ("attempt_id", "attempt_id"),
                        ),
                    ),
                    (
                        "projection_versions",
                        ProjectionVersion,
                        (
                            ("version_id", "version_id"),
                            ("projection_id", "projection_id"),
                            ("source_version_id", "source_version_id"),
                            ("attempt_id", "attempt_id"),
                            ("receipt_id", "receipt_id"),
                        ),
                    ),
                    (
                        "projection_verifications",
                        ProjectionVerification,
                        (
                            ("verification_id", "verification_id"),
                            ("version_id", "version_id"),
                            ("receipt_id", "receipt_id"),
                            ("outcome", "outcome"),
                        ),
                    ),
                    (
                        "projection_activations",
                        ProjectionActivation,
                        (
                            ("activation_id", "activation_id"),
                            ("series_id", "series_id"),
                            ("projection_id", "projection_id"),
                            ("version_id", "version_id"),
                            ("previous_version_id", "previous_version_id"),
                            ("action", "action"),
                            ("activation_scope", "activation_scope"),
                        ),
                    ),
                )
                records_by_table: dict[str, dict[str, object]] = {
                    table: {} for table, _record_type, _columns in table_contracts
                }
                for table, record_type, columns in table_contracts:
                    for row in connection.execute(
                        f"SELECT rowid AS storage_rowid, * FROM {table}"
                    ).fetchall():
                        label = f"{table} row {row['storage_rowid']}"
                        record = self._integrity_record(row, record_type, label)
                        identity_attribute = columns[0][1]
                        records_by_table[table][
                            str(getattr(record, identity_attribute))
                        ] = record
                        self._integrity_columns(
                            row,
                            {
                                column: getattr(record, attribute)
                                for column, attribute in columns
                            },
                            label,
                        )

                attempts: dict[str, tuple[ProjectionAttempt, int, str]] = {}
                for row in connection.execute(
                    "SELECT rowid AS storage_rowid, * FROM projection_attempts"
                ).fetchall():
                    label = f"projection_attempts row {row['storage_rowid']}"
                    attempt = self._integrity_record(
                        row, ProjectionAttempt, label
                    )
                    assert isinstance(attempt, ProjectionAttempt)
                    self._integrity_columns(
                        row,
                        {
                            "attempt_id": attempt.attempt_id,
                            "projection_id": attempt.projection_id,
                            "source_version_id": attempt.source_version_id,
                            "idempotency_key": attempt.idempotency_key,
                            "status": attempt.status,
                        },
                        label,
                    )
                    revision = row["revision"]
                    if type(revision) is not int or revision < 0:
                        raise ContractError(
                            f"catalog integrity check failed: {label}.revision is invalid"
                        )
                    attempts[attempt.attempt_id] = (
                        attempt,
                        revision,
                        str(row["payload_json"]),
                    )

                events: dict[
                    str,
                    list[tuple[int, str | None, ProjectionAttempt, str, str]],
                ] = {attempt_id: [] for attempt_id in attempts}
                for row in connection.execute(
                    "SELECT * FROM projection_attempt_events ORDER BY attempt_id, revision"
                ).fetchall():
                    label = f"projection_attempt_events row {row['sequence']}"
                    snapshot = self._integrity_record(row, ProjectionAttempt, label)
                    assert isinstance(snapshot, ProjectionAttempt)
                    self._integrity_columns(
                        row,
                        {
                            "attempt_id": snapshot.attempt_id,
                            "to_status": snapshot.status,
                        },
                        label,
                    )
                    revision = row["revision"]
                    if type(revision) is not int or revision < 0:
                        raise ContractError(
                            f"catalog integrity check failed: {label}.revision is invalid"
                        )
                    events.setdefault(snapshot.attempt_id, []).append(
                        (
                            revision,
                            None if row["from_status"] is None else str(row["from_status"]),
                            snapshot,
                            str(row["payload_json"]),
                            str(row["occurred_at"]),
                        )
                    )

                for attempt_id, (current, current_revision, current_payload) in attempts.items():
                    history = events.get(attempt_id, [])
                    revisions = tuple(item[0] for item in history)
                    if revisions != tuple(range(current_revision + 1)):
                        raise ContractError(
                            "catalog integrity check failed: projection attempt "
                            f"{attempt_id} has an inconsistent revision history"
                        )
                    previous_snapshot: ProjectionAttempt | None = None
                    previous_occurred_at: str | None = None
                    for revision, from_status, snapshot, _, occurred_at in history:
                        expected_from = (
                            None if previous_snapshot is None else previous_snapshot.status
                        )
                        if from_status != expected_from:
                            raise ContractError(
                                "catalog integrity check failed: projection attempt "
                                f"{attempt_id} has a broken status chain"
                            )
                        if revision == 0:
                            if (
                                snapshot.status != "requested"
                                or occurred_at != snapshot.started_at
                            ):
                                raise ContractError(
                                    "catalog integrity check failed: projection attempt "
                                    f"{attempt_id} has an invalid initial event"
                                )
                        else:
                            assert previous_snapshot is not None
                            assert previous_occurred_at is not None
                            try:
                                occurred_at = _require_not_before(
                                    occurred_at,
                                    previous_occurred_at,
                                    "projection attempt event occurred_at",
                                )
                            except ContractError as exc:
                                raise ContractError(
                                    "catalog integrity check failed: projection attempt "
                                    f"{attempt_id} has non-causal event timestamps"
                                ) from exc
                            try:
                                reconstructed = transition_attempt(
                                    previous_snapshot,
                                    snapshot.status,
                                    at=occurred_at,
                                    plan_id=snapshot.plan_id,
                                    artifact_hash=snapshot.artifact_hash,
                                    receipt_id=snapshot.receipt_id,
                                    failure_code=snapshot.failure_code,
                                    failure_message=snapshot.failure_message,
                                )
                            except ContractError as exc:
                                raise ContractError(
                                    "catalog integrity check failed: projection attempt "
                                    f"{attempt_id} has an invalid state transition"
                                ) from exc
                            if reconstructed != snapshot:
                                raise ContractError(
                                    "catalog integrity check failed: projection attempt "
                                    f"{attempt_id} event does not follow from its prior snapshot"
                                )
                        previous_snapshot = snapshot
                        previous_occurred_at = occurred_at
                    if not history or history[-1][2] != current or history[-1][3] != current_payload:
                        raise ContractError(
                            "catalog integrity check failed: projection attempt "
                            f"{attempt_id} current snapshot does not match its final event"
                        )

                source_systems = records_by_table["source_systems"]
                source_assets = records_by_table["source_assets"]
                for raw_asset in source_assets.values():
                    assert isinstance(raw_asset, SourceAsset)
                    if raw_asset.system_id not in source_systems:
                        raise ContractError(
                            "catalog integrity check failed: source asset references an "
                            "unknown source system"
                        )

                source_versions = records_by_table["source_versions"]
                for raw_version in source_versions.values():
                    assert isinstance(raw_version, SourceVersion)
                    if raw_version.asset_id not in source_assets:
                        raise ContractError(
                            "catalog integrity check failed: source version references an "
                            "unknown source asset"
                        )
                    predecessor_id = raw_version.predecessor_version_id
                    if predecessor_id is None:
                        continue
                    predecessor = source_versions.get(predecessor_id)
                    if not isinstance(predecessor, SourceVersion):
                        raise ContractError(
                            "catalog integrity check failed: source-version predecessor "
                            "is missing from its payload graph"
                        )
                    if predecessor.asset_id != raw_version.asset_id:
                        raise ContractError(
                            "catalog integrity check failed: source-version predecessor "
                            "belongs to a different asset"
                        )
                    _require_not_before(
                        raw_version.observed_at,
                        predecessor.observed_at,
                        "catalog source version observed_at",
                    )

                visited_versions: set[str] = set()
                visiting_versions: set[str] = set()

                def visit_source_version(version_id: str) -> None:
                    if version_id in visiting_versions:
                        raise ContractError(
                            "catalog integrity check failed: source-version predecessor "
                            "graph contains a cycle"
                        )
                    if version_id in visited_versions:
                        return
                    visiting_versions.add(version_id)
                    version = source_versions[version_id]
                    assert isinstance(version, SourceVersion)
                    if version.predecessor_version_id is not None:
                        visit_source_version(version.predecessor_version_id)
                    visiting_versions.remove(version_id)
                    visited_versions.add(version_id)

                for version_id in source_versions:
                    visit_source_version(version_id)

                specs = records_by_table["projection_specs"]
                series_assets: dict[str, str] = {}
                for raw_spec in specs.values():
                    assert isinstance(raw_spec, ProjectionSpec)
                    if raw_spec.asset_id not in source_assets:
                        raise ContractError(
                            "catalog integrity check failed: projection spec references an "
                            "unknown source asset"
                        )
                    source_version = source_versions.get(raw_spec.source_version_id)
                    if not isinstance(source_version, SourceVersion):
                        raise ContractError(
                            "catalog integrity check failed: projection spec source version "
                            "is missing from its payload graph"
                        )
                    if source_version.asset_id != raw_spec.asset_id:
                        raise ContractError(
                            "catalog integrity check failed: projection spec and source "
                            "version name different assets"
                        )
                    _require_not_before(
                        raw_spec.created_at,
                        source_version.observed_at,
                        "catalog projection spec created_at",
                    )
                    series_asset = series_assets.setdefault(
                        raw_spec.series_id, raw_spec.asset_id
                    )
                    if series_asset != raw_spec.asset_id:
                        raise ContractError(
                            "catalog integrity check failed: projection series generations "
                            "name different source assets"
                        )

                for attempt_id, (attempt, _revision, _payload) in attempts.items():
                    spec = specs.get(attempt.projection_id)
                    if not isinstance(spec, ProjectionSpec):
                        raise ContractError(
                            "catalog integrity check failed: projection attempt spec is missing"
                        )
                    if attempt.source_version_id != spec.source_version_id:
                        raise ContractError(
                            "catalog integrity check failed: projection attempt does not use "
                            "the spec's exact source version"
                        )
                    _require_not_before(
                        attempt.started_at,
                        spec.created_at,
                        "catalog projection attempt started_at",
                    )

                receipts = records_by_table["receipts"]
                for raw_receipt in receipts.values():
                    assert isinstance(raw_receipt, ReceiptRecord)
                    attempt_entry = attempts.get(raw_receipt.attempt_id)
                    spec = specs.get(raw_receipt.projection_id)
                    if attempt_entry is None or not isinstance(spec, ProjectionSpec):
                        raise ContractError(
                            "catalog integrity check failed: receipt attempt or spec is missing"
                        )
                    attempt = attempt_entry[0]
                    if attempt.projection_id != raw_receipt.projection_id:
                        raise ContractError(
                            "catalog integrity check failed: receipt contradicts its attempt"
                        )
                    applying_times = [
                        occurred_at
                        for _revision, _from, snapshot, _payload, occurred_at in events[
                            attempt.attempt_id
                        ]
                        if snapshot.status == "applying"
                    ]
                    if len(applying_times) != 1:
                        raise ContractError(
                            "catalog integrity check failed: receipt attempt has no exact "
                            "applying event"
                        )
                    _require_not_before(
                        raw_receipt.recorded_at,
                        applying_times[0],
                        "catalog receipt recorded_at",
                    )
                    if attempt.completed_at is not None:
                        _require_not_before(
                            attempt.completed_at,
                            raw_receipt.recorded_at,
                            "catalog final attempt timestamp",
                        )
                    normalized = raw_receipt.index_receipt
                    if (
                        attempt.plan_id != normalized.plan_id
                        or attempt.artifact_hash != normalized.artifact_hash
                        or (spec.connection_id, spec.region, spec.namespace)
                        != (
                            normalized.connection_id,
                            normalized.region,
                            normalized.namespace,
                        )
                        or canonical_json(spec.configuration["expected_receipt_source"])
                        != canonical_json(raw_receipt.payload.get("source"))
                        or spec.configuration["expected_receipt_source_kind"]
                        != normalized.source_kind
                        or spec.configuration["expected_receipt_site_id"]
                        != normalized.site_id
                        or spec.configuration["expected_receipt_artifact_hash"]
                        != normalized.artifact_hash
                        or canonical_json(spec.configuration["embedding"])
                        != canonical_json(normalized.to_dict()["embedding"])
                        or canonical_json(spec.configuration["ranking"])
                        != canonical_json(normalized.ranking.to_dict())
                    ):
                        raise ContractError(
                            "catalog integrity check failed: receipt does not satisfy its "
                            "attempt and immutable projection spec"
                        )

                projection_versions = records_by_table["projection_versions"]
                for raw_version in projection_versions.values():
                    assert isinstance(raw_version, ProjectionVersion)
                    attempt_entry = attempts.get(raw_version.attempt_id)
                    receipt = receipts.get(raw_version.receipt_id)
                    spec = specs.get(raw_version.projection_id)
                    if (
                        attempt_entry is None
                        or not isinstance(receipt, ReceiptRecord)
                        or not isinstance(spec, ProjectionSpec)
                    ):
                        raise ContractError(
                            "catalog integrity check failed: projection version closure is missing"
                        )
                    attempt = attempt_entry[0]
                    if (
                        attempt.status != "succeeded"
                        or attempt.projection_id != raw_version.projection_id
                        or attempt.source_version_id != raw_version.source_version_id
                        or attempt.receipt_id != raw_version.receipt_id
                        or receipt.attempt_id != raw_version.attempt_id
                    ):
                        raise ContractError(
                            "catalog integrity check failed: projection version contradicts "
                            "its succeeded attempt or receipt"
                        )
                    assert attempt.completed_at is not None
                    _require_not_before(
                        raw_version.created_at,
                        attempt.completed_at,
                        "catalog projection version created_at",
                    )
                    _require_not_before(
                        raw_version.created_at,
                        receipt.recorded_at,
                        "catalog projection version created_at",
                    )
                    fixture_only = spec.configuration["fixture_only"] is True
                    if fixture_only != (
                        raw_version.verification_status == "simulated_fixture"
                    ):
                        raise ContractError(
                            "catalog integrity check failed: fixture and projection-version "
                            "verification modes disagree"
                        )
                    if (
                        raw_version.retained_stale_rows
                        != receipt.index_receipt.stale_rows_retained
                    ):
                        raise ContractError(
                            "catalog integrity check failed: projection retained stale rows "
                            "do not match the validated receipt"
                        )

                verifications = records_by_table["projection_verifications"]
                verification_by_version: dict[str, ProjectionVerification] = {}
                for raw_verification in verifications.values():
                    assert isinstance(raw_verification, ProjectionVerification)
                    version = projection_versions.get(raw_verification.version_id)
                    receipt = receipts.get(raw_verification.receipt_id)
                    if not isinstance(version, ProjectionVersion) or not isinstance(
                        receipt, ReceiptRecord
                    ):
                        raise ContractError(
                            "catalog integrity check failed: verification closure is missing"
                        )
                    if version.receipt_id != raw_verification.receipt_id:
                        raise ContractError(
                            "catalog integrity check failed: verification receipt mismatch"
                        )
                    spec = specs.get(version.projection_id)
                    if (
                        not isinstance(spec, ProjectionSpec)
                        or version.verification_status != "applied_unverified"
                        or spec.configuration["fixture_only"] is True
                    ):
                        raise ContractError(
                            "catalog integrity check failed: independent verification is "
                            "valid only for a non-fixture applied_unverified version"
                        )
                    _require_not_before(
                        raw_verification.verified_at,
                        version.created_at,
                        "catalog verification verified_at",
                    )
                    _require_not_before(
                        raw_verification.verified_at,
                        receipt.recorded_at,
                        "catalog verification verified_at",
                    )
                    if raw_verification.evidence_hash != receipt.payload_sha256:
                        raise ContractError(
                            "catalog integrity check failed: verification evidence mismatch"
                        )
                    verification_by_version[version.version_id] = raw_verification

                active_by_scope: dict[tuple[str, str], ProjectionActivation] = {}
                previously_active_by_scope: dict[tuple[str, str], set[str]] = {}
                for row in connection.execute(
                    "SELECT payload_json FROM projection_activations ORDER BY sequence"
                ).fetchall():
                    activation = ProjectionActivation.from_dict(
                        json.loads(str(row["payload_json"]))
                    )
                    version = projection_versions.get(activation.version_id)
                    if not isinstance(version, ProjectionVersion):
                        raise ContractError(
                            "catalog integrity check failed: activation version is missing"
                        )
                    spec = specs.get(version.projection_id)
                    if not isinstance(spec, ProjectionSpec) or (
                        activation.projection_id != version.projection_id
                        or activation.series_id != spec.series_id
                    ):
                        raise ContractError(
                            "catalog integrity check failed: activation contradicts its series"
                        )
                    verification = verification_by_version.get(version.version_id)
                    outcome = None if verification is None else verification.outcome
                    if not self._activation_eligible(
                        version, spec, outcome, activation.activation_scope
                    ):
                        raise ContractError(
                            "catalog integrity check failed: activation is not eligible"
                        )
                    _require_not_before(
                        activation.activated_at,
                        version.created_at,
                        "catalog activation activated_at",
                    )
                    if verification is not None:
                        _require_not_before(
                            activation.activated_at,
                            verification.verified_at,
                            "catalog activation activated_at",
                        )
                    scope = (activation.series_id, activation.activation_scope)
                    previous = active_by_scope.get(scope)
                    expected_previous = None if previous is None else previous.version_id
                    if activation.previous_version_id != expected_previous:
                        raise ContractError(
                            "catalog integrity check failed: activation pointer history is broken"
                        )
                    if activation.version_id == expected_previous:
                        raise ContractError(
                            "catalog integrity check failed: activation selects the already "
                            "current projection version"
                        )
                    previously_active = previously_active_by_scope.setdefault(scope, set())
                    if (
                        activation.action == "rollback"
                        and activation.version_id not in previously_active
                    ):
                        raise ContractError(
                            "catalog integrity check failed: rollback target was never "
                            "previously active"
                        )
                    if previous is not None:
                        _require_not_before(
                            activation.activated_at,
                            previous.activated_at,
                            "catalog activation activated_at",
                        )
                    previously_active.add(activation.version_id)
                    active_by_scope[scope] = activation
            except sqlite3.DatabaseError as exc:
                raise ContractError(
                    f"catalog integrity check failed: SQLite could not complete the audit: {exc}"
                ) from exc
            finally:
                if started_transaction and connection.in_transaction:
                    connection.rollback()

    @staticmethod
    def _translate_integrity(exc: sqlite3.IntegrityError, operation: str) -> ContractError:
        return ContractError(f"{operation} violates catalog relationships or uniqueness: {exc}")

    @staticmethod
    def _decode(row: sqlite3.Row | None, record_type: type[object]) -> object | None:
        if row is None:
            return None
        import json

        return record_type.from_dict(json.loads(str(row["payload_json"])))

    def _existing_payload(
        self, connection: sqlite3.Connection, table: str, key_column: str, key: str
    ) -> str | None:
        row = connection.execute(
            f"SELECT payload_json FROM {table} WHERE {key_column} = ?", (key,)
        ).fetchone()
        return None if row is None else str(row["payload_json"])

    @staticmethod
    def _ensure_immutable(existing: str, desired: str, label: str) -> None:
        if existing != desired:
            raise ContractError(f"{label} is immutable and already has different data")

    def add_source_system(self, system: SourceSystem) -> SourceSystem:
        payload = self._payload(system)
        with self._transaction() as connection:
            existing = self._existing_payload(
                connection, "source_systems", "system_id", system.system_id
            )
            if existing is not None:
                self._ensure_immutable(existing, payload, f"source system {system.system_id}")
                return system
            connection.execute(
                "INSERT INTO source_systems(system_id, payload_json) VALUES (?, ?)",
                (system.system_id, payload),
            )
        return system

    def get_source_system(self, system_id: str) -> SourceSystem | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM source_systems WHERE system_id = ?", (system_id,)
            ).fetchone()
        return self._decode(row, SourceSystem)  # type: ignore[return-value]

    def source_systems(self) -> tuple[SourceSystem, ...]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT payload_json FROM source_systems ORDER BY system_id"
            ).fetchall()
        return tuple(self._decode(row, SourceSystem) for row in rows)  # type: ignore[misc]

    def add_source_asset(self, asset: SourceAsset) -> SourceAsset:
        payload = self._payload(asset)
        with self._transaction() as connection:
            existing = self._existing_payload(connection, "source_assets", "asset_id", asset.asset_id)
            if existing is not None:
                self._ensure_immutable(existing, payload, f"source asset {asset.asset_id}")
                return asset
            try:
                connection.execute(
                    "INSERT INTO source_assets(asset_id, system_id, payload_json) VALUES (?, ?, ?)",
                    (asset.asset_id, asset.system_id, payload),
                )
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, "adding source asset") from exc
        return asset

    def get_source_asset(self, asset_id: str) -> SourceAsset | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM source_assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
        return self._decode(row, SourceAsset)  # type: ignore[return-value]

    def source_assets(self, system_id: str | None = None) -> tuple[SourceAsset, ...]:
        with self._lock:
            if system_id is None:
                rows = self._connection.execute(
                    "SELECT payload_json FROM source_assets ORDER BY asset_id"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT payload_json FROM source_assets WHERE system_id = ? ORDER BY asset_id",
                    (system_id,),
                ).fetchall()
        return tuple(self._decode(row, SourceAsset) for row in rows)  # type: ignore[misc]

    def add_source_version(self, version: SourceVersion) -> SourceVersion:
        payload = self._payload(version)
        with self._transaction() as connection:
            existing = self._existing_payload(
                connection, "source_versions", "version_id", version.version_id
            )
            if existing is not None:
                self._ensure_immutable(existing, payload, f"source version {version.version_id}")
                return version
            if version.predecessor_version_id is not None:
                predecessor_row = connection.execute(
                    "SELECT asset_id, payload_json FROM source_versions WHERE version_id = ?",
                    (version.predecessor_version_id,),
                ).fetchone()
                if predecessor_row is None:
                    raise ContractError("source-version predecessor does not exist")
                if predecessor_row["asset_id"] != version.asset_id:
                    raise ContractError("source-version predecessor belongs to a different asset")
                predecessor = SourceVersion.from_dict(
                    json.loads(str(predecessor_row["payload_json"]))
                )
                _require_not_before(
                    version.observed_at,
                    predecessor.observed_at,
                    "source version observed_at",
                )
            try:
                connection.execute(
                    """
                    INSERT INTO source_versions(
                        version_id, asset_id, predecessor_version_id, payload_json
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        version.version_id,
                        version.asset_id,
                        version.predecessor_version_id,
                        payload,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, "adding source version") from exc
        return version

    def get_source_version(self, version_id: str) -> SourceVersion | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM source_versions WHERE version_id = ?", (version_id,)
            ).fetchone()
        return self._decode(row, SourceVersion)  # type: ignore[return-value]

    def source_version_history(self, asset_id: str) -> tuple[SourceVersion, ...]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT payload_json FROM source_versions WHERE asset_id = ? ORDER BY rowid",
                (asset_id,),
            ).fetchall()
        return tuple(self._decode(row, SourceVersion) for row in rows)  # type: ignore[misc]

    def add_projection_spec(self, spec: ProjectionSpec) -> ProjectionSpec:
        payload = self._payload(spec)
        with self._transaction() as connection:
            existing = self._existing_payload(
                connection, "projection_specs", "projection_id", spec.projection_id
            )
            if existing is not None:
                self._ensure_immutable(existing, payload, f"projection spec {spec.projection_id}")
                return spec
            source_row = connection.execute(
                "SELECT asset_id, payload_json FROM source_versions WHERE version_id = ?",
                (spec.source_version_id,),
            ).fetchone()
            if source_row is None:
                raise ContractError("projection generation source version does not exist")
            if source_row["asset_id"] != spec.asset_id:
                raise ContractError(
                    "projection generation source version belongs to a different asset"
                )
            source_version = SourceVersion.from_dict(
                json.loads(str(source_row["payload_json"]))
            )
            _require_not_before(
                spec.created_at,
                source_version.observed_at,
                "projection spec created_at",
            )
            series_row = connection.execute(
                """
                SELECT asset_id FROM projection_specs
                WHERE series_id = ? ORDER BY generation LIMIT 1
                """,
                (spec.series_id,),
            ).fetchone()
            if series_row is not None and series_row["asset_id"] != spec.asset_id:
                raise ContractError(
                    "projection series generations must belong to one source asset"
                )
            try:
                connection.execute(
                    """
                    INSERT INTO projection_specs(
                        projection_id, series_id, asset_id, source_version_id,
                        target_kind, connection_id, region, namespace,
                        generation, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        spec.projection_id,
                        spec.series_id,
                        spec.asset_id,
                        spec.source_version_id,
                        spec.target_kind,
                        spec.connection_id,
                        spec.region,
                        spec.namespace,
                        spec.generation,
                        payload,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, "adding projection spec") from exc
        return spec

    def get_projection_spec(self, projection_id: str) -> ProjectionSpec | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM projection_specs WHERE projection_id = ?",
                (projection_id,),
            ).fetchone()
        return self._decode(row, ProjectionSpec)  # type: ignore[return-value]

    def projection_specs(self, asset_id: str | None = None) -> tuple[ProjectionSpec, ...]:
        with self._lock:
            if asset_id is None:
                rows = self._connection.execute(
                    "SELECT payload_json FROM projection_specs ORDER BY projection_id"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT payload_json FROM projection_specs WHERE asset_id = ? ORDER BY generation",
                    (asset_id,),
                ).fetchall()
        return tuple(self._decode(row, ProjectionSpec) for row in rows)  # type: ignore[misc]

    def start_projection_attempt(self, attempt: ProjectionAttempt) -> ProjectionAttempt:
        if attempt.status != "requested":
            raise ContractError("new projection attempts must start in requested state")
        payload = self._payload(attempt)
        with self._transaction() as connection:
            idempotent_row = connection.execute(
                """
                SELECT payload_json FROM projection_attempts
                WHERE projection_id = ? AND idempotency_key = ?
                """,
                (attempt.projection_id, attempt.idempotency_key),
            ).fetchone()
            if idempotent_row is not None:
                existing = ProjectionAttempt.from_dict(
                    __import__("json").loads(str(idempotent_row["payload_json"]))
                )
                if (
                    existing.source_version_id != attempt.source_version_id
                    or canonical_json(existing.metadata) != canonical_json(attempt.metadata)
                ):
                    raise ContractError(
                        "idempotency_key was already used for a different projection request"
                    )
                return existing
            spec_row = connection.execute(
                """
                SELECT asset_id, source_version_id, payload_json FROM projection_specs
                WHERE projection_id = ?
                """,
                (attempt.projection_id,),
            ).fetchone()
            source_row = connection.execute(
                "SELECT asset_id FROM source_versions WHERE version_id = ?",
                (attempt.source_version_id,),
            ).fetchone()
            if spec_row is None or source_row is None:
                raise ContractError("projection spec and source version must exist before an attempt")
            if spec_row["asset_id"] != source_row["asset_id"]:
                raise ContractError("projection attempt source version belongs to a different asset")
            if spec_row["source_version_id"] != attempt.source_version_id:
                raise ContractError(
                    "projection attempt must use the exact source version bound to its generation"
                )
            spec = ProjectionSpec.from_dict(
                json.loads(str(spec_row["payload_json"]))
            )
            _require_not_before(
                attempt.started_at,
                spec.created_at,
                "projection attempt started_at",
            )
            try:
                connection.execute(
                    """
                    INSERT INTO projection_attempts(
                        attempt_id, projection_id, source_version_id,
                        idempotency_key, status, revision, payload_json
                    ) VALUES (?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        attempt.attempt_id,
                        attempt.projection_id,
                        attempt.source_version_id,
                        attempt.idempotency_key,
                        attempt.status,
                        payload,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO projection_attempt_events(
                        attempt_id, revision, from_status, to_status, occurred_at, payload_json
                    ) VALUES (?, 0, NULL, ?, ?, ?)
                    """,
                    (attempt.attempt_id, attempt.status, attempt.started_at, payload),
                )
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, "starting projection attempt") from exc
        return attempt

    # Concise alias for callers that prefer command-style naming.
    start_attempt = start_projection_attempt

    def get_projection_attempt(self, attempt_id: str) -> ProjectionAttempt | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM projection_attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
        return self._decode(row, ProjectionAttempt)  # type: ignore[return-value]

    def projection_attempts(
        self, projection_id: str | None = None
    ) -> tuple[ProjectionAttempt, ...]:
        """Return every current attempt snapshot in stable identifier order."""

        with self._lock:
            if projection_id is None:
                rows = self._connection.execute(
                    "SELECT payload_json FROM projection_attempts ORDER BY attempt_id"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """
                    SELECT payload_json FROM projection_attempts
                    WHERE projection_id = ? ORDER BY attempt_id
                    """,
                    (projection_id,),
                ).fetchall()
        return tuple(self._decode(row, ProjectionAttempt) for row in rows)  # type: ignore[misc]

    def transition_projection_attempt(
        self,
        attempt_id: str,
        status: str,
        *,
        at: str | None = None,
        plan_id: str | None = None,
        artifact_hash: str | None = None,
        receipt_id: str | None = None,
        failure_code: str | None = None,
        failure_message: str | None = None,
    ) -> ProjectionAttempt:
        occurred_at = canonical_timestamp(at or utc_now(), "transition timestamp")
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT revision, payload_json FROM projection_attempts WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()
            if row is None:
                raise ContractError(f"unknown projection attempt {attempt_id}")
            current = ProjectionAttempt.from_dict(__import__("json").loads(str(row["payload_json"])))
            if current.status == status:
                supplied = {
                    "plan_id": plan_id,
                    "artifact_hash": artifact_hash,
                    "receipt_id": receipt_id,
                    "failure_code": failure_code,
                    "failure_message": failure_message,
                }
                for name, value in supplied.items():
                    if value is not None and getattr(current, name) != value:
                        raise ContractError(
                            f"idempotent {status} transition contradicts existing {name}"
                        )
                return current
            latest_event_row = connection.execute(
                """
                SELECT occurred_at FROM projection_attempt_events
                WHERE attempt_id = ? ORDER BY revision DESC LIMIT 1
                """,
                (attempt_id,),
            ).fetchone()
            if latest_event_row is None:  # pragma: no cover - write transaction is atomic
                raise ContractError("projection attempt is missing its initial event")
            occurred_at = _require_not_before(
                occurred_at,
                str(latest_event_row["occurred_at"]),
                "projection attempt transition",
            )
            receipt_row = connection.execute(
                "SELECT receipt_id, payload_json FROM receipts WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()
            if status == "succeeded":
                if receipt_row is None:
                    raise ContractError("an attempt cannot succeed before its receipt is recorded")
                if receipt_id is None:
                    receipt_id = str(receipt_row["receipt_id"])
                elif receipt_id != receipt_row["receipt_id"]:
                    raise ContractError("attempt receipt_id does not match its recorded receipt")
            if receipt_row is not None and status in FINAL_ATTEMPT_STATUSES:
                receipt = ReceiptRecord.from_dict(json.loads(str(receipt_row["payload_json"])))
                occurred_at = _require_not_before(
                    occurred_at,
                    receipt.recorded_at,
                    "final attempt timestamp",
                )
            next_attempt = transition_attempt(
                current,
                status,
                at=occurred_at,
                plan_id=plan_id,
                artifact_hash=artifact_hash,
                receipt_id=receipt_id,
                failure_code=failure_code,
                failure_message=failure_message,
            )
            revision = int(row["revision"]) + 1
            payload = self._payload(next_attempt)
            connection.execute(
                """
                UPDATE projection_attempts
                SET status = ?, revision = ?, payload_json = ?
                WHERE attempt_id = ? AND revision = ?
                """,
                (status, revision, payload, attempt_id, revision - 1),
            )
            connection.execute(
                """
                INSERT INTO projection_attempt_events(
                    attempt_id, revision, from_status, to_status, occurred_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (attempt_id, revision, current.status, status, occurred_at, payload),
            )
        return next_attempt

    transition_attempt = transition_projection_attempt

    def projection_attempt_history(self, attempt_id: str) -> tuple[ProjectionAttempt, ...]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT payload_json FROM projection_attempt_events
                WHERE attempt_id = ? ORDER BY revision
                """,
                (attempt_id,),
            ).fetchall()
        return tuple(self._decode(row, ProjectionAttempt) for row in rows)  # type: ignore[misc]

    def append_receipt(self, receipt: ReceiptRecord) -> ReceiptRecord:
        payload = self._payload(receipt)
        with self._transaction() as connection:
            existing = self._existing_payload(
                connection, "receipts", "receipt_id", receipt.receipt_id
            )
            if existing is not None:
                self._ensure_immutable(existing, payload, f"receipt {receipt.receipt_id}")
                return receipt
            attempt_row = connection.execute(
                """
                SELECT projection_id, status, payload_json
                FROM projection_attempts WHERE attempt_id = ?
                """,
                (receipt.attempt_id,),
            ).fetchone()
            if attempt_row is None or attempt_row["projection_id"] != receipt.projection_id:
                raise ContractError("receipt does not belong to an existing projection attempt")
            if attempt_row["status"] not in {"applying", "succeeded"}:
                raise ContractError("receipt may only be recorded for an applying attempt")
            latest_event_row = connection.execute(
                """
                SELECT occurred_at FROM projection_attempt_events
                WHERE attempt_id = ? ORDER BY revision DESC LIMIT 1
                """,
                (receipt.attempt_id,),
            ).fetchone()
            if latest_event_row is None:  # pragma: no cover - attempt insert is atomic
                raise ContractError("receipt attempt is missing its lifecycle event")
            _require_not_before(
                receipt.recorded_at,
                str(latest_event_row["occurred_at"]),
                "receipt recorded_at",
            )
            spec_row = connection.execute(
                """
                SELECT connection_id, region, namespace, payload_json
                FROM projection_specs
                WHERE projection_id = ?
                """,
                (receipt.projection_id,),
            ).fetchone()
            if spec_row is None:
                raise ContractError("receipt projection spec does not exist")
            attempt = ProjectionAttempt.from_dict(
                __import__("json").loads(str(attempt_row["payload_json"]))
            )
            normalized = receipt.index_receipt
            expected_target = (
                str(spec_row["connection_id"]),
                str(spec_row["region"]),
                str(spec_row["namespace"]),
            )
            actual_target = (
                normalized.connection_id,
                normalized.region,
                normalized.namespace,
            )
            if actual_target != expected_target:
                raise ContractError("receipt target contradicts the projection spec")
            if normalized.plan_id != attempt.plan_id:
                raise ContractError("receipt plan_id contradicts the projection attempt")
            if normalized.artifact_hash != attempt.artifact_hash:
                raise ContractError("receipt artifact_hash contradicts the projection attempt")
            spec = ProjectionSpec.from_dict(
                __import__("json").loads(str(spec_row["payload_json"]))
            )
            expected_artifact = spec.configuration.get(
                "expected_receipt_artifact_hash"
            )
            if expected_artifact is not None and (
                str(expected_artifact).removeprefix("sha256:")
                != normalized.artifact_hash.removeprefix("sha256:")
            ):
                raise ContractError(
                    "receipt artifact_hash contradicts the source-bound projection spec"
                )
            expected_source = spec.configuration.get("expected_receipt_source")
            if expected_source is not None and canonical_json(expected_source) != canonical_json(
                receipt.payload.get("source")
            ):
                raise ContractError("receipt source contradicts the projection spec")
            if normalized.source_kind != spec.configuration.get(
                "expected_receipt_source_kind"
            ):
                raise ContractError("receipt source_kind contradicts the projection spec")
            if normalized.site_id != spec.configuration.get("expected_receipt_site_id"):
                raise ContractError("receipt site_id contradicts the projection spec")
            expected_embedding = spec.configuration.get("embedding")
            if expected_embedding is not None and canonical_json(expected_embedding) != canonical_json(
                normalized.to_dict()["embedding"]
            ):
                raise ContractError("receipt embedding contradicts the projection spec")
            expected_ranking = spec.configuration.get("ranking")
            if expected_ranking is not None and canonical_json(expected_ranking) != canonical_json(
                normalized.ranking.to_dict()
            ):
                raise ContractError("receipt ranking contradicts the projection spec")
            try:
                connection.execute(
                    """
                    INSERT INTO receipts(receipt_id, projection_id, attempt_id, payload_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (receipt.receipt_id, receipt.projection_id, receipt.attempt_id, payload),
                )
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, "recording receipt") from exc
        return receipt

    record_receipt = append_receipt

    def get_receipt(self, receipt_id: str) -> ReceiptRecord | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM receipts WHERE receipt_id = ?", (receipt_id,)
            ).fetchone()
        return self._decode(row, ReceiptRecord)  # type: ignore[return-value]

    def receipt_history(self, projection_id: str) -> tuple[ReceiptRecord, ...]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT payload_json FROM receipts
                WHERE projection_id = ? ORDER BY sequence
                """,
                (projection_id,),
            ).fetchall()
        return tuple(self._decode(row, ReceiptRecord) for row in rows)  # type: ignore[misc]

    def receipts(self, projection_id: str | None = None) -> tuple[ReceiptRecord, ...]:
        """Return every preserved receipt in append order."""

        with self._lock:
            if projection_id is None:
                rows = self._connection.execute(
                    "SELECT payload_json FROM receipts ORDER BY sequence"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """
                    SELECT payload_json FROM receipts
                    WHERE projection_id = ? ORDER BY sequence
                    """,
                    (projection_id,),
                ).fetchall()
        return tuple(self._decode(row, ReceiptRecord) for row in rows)  # type: ignore[misc]

    def add_projection_version(self, version: ProjectionVersion) -> ProjectionVersion:
        if version.verification_status not in {
            "applied_unverified",
            "simulated_fixture",
        }:
            raise ContractError(
                "projection verification must be recorded independently after the version"
            )
        payload = self._payload(version)
        with self._transaction() as connection:
            existing = self._existing_payload(
                connection, "projection_versions", "version_id", version.version_id
            )
            if existing is not None:
                self._ensure_immutable(existing, payload, f"projection version {version.version_id}")
                return version
            attempt_row = connection.execute(
                """
                SELECT projection_id, source_version_id, status, payload_json
                FROM projection_attempts WHERE attempt_id = ?
                """,
                (version.attempt_id,),
            ).fetchone()
            if attempt_row is None or attempt_row["status"] != "succeeded":
                raise ContractError("projection versions require a succeeded attempt")
            attempt = ProjectionAttempt.from_dict(
                __import__("json").loads(str(attempt_row["payload_json"]))
            )
            if (
                attempt.projection_id != version.projection_id
                or attempt.source_version_id != version.source_version_id
                or attempt.receipt_id != version.receipt_id
            ):
                raise ContractError("projection version contradicts its successful attempt")
            receipt_row = connection.execute(
                "SELECT payload_json FROM receipts WHERE receipt_id = ?",
                (version.receipt_id,),
            ).fetchone()
            if receipt_row is None:
                raise ContractError("projection version receipt does not exist")
            receipt = ReceiptRecord.from_dict(
                __import__("json").loads(str(receipt_row["payload_json"]))
            )
            assert attempt.completed_at is not None
            _require_not_before(
                version.created_at,
                attempt.completed_at,
                "projection version created_at",
            )
            _require_not_before(
                version.created_at,
                receipt.recorded_at,
                "projection version created_at",
            )
            if version.retained_stale_rows != receipt.index_receipt.stale_rows_retained:
                raise ContractError(
                    "projection retained_stale_rows must match its validated receipt"
                )
            spec_row = connection.execute(
                "SELECT payload_json FROM projection_specs WHERE projection_id = ?",
                (version.projection_id,),
            ).fetchone()
            if spec_row is None:  # pragma: no cover - attempt relationship protects this
                raise ContractError("projection version spec does not exist")
            spec = ProjectionSpec.from_dict(
                __import__("json").loads(str(spec_row["payload_json"]))
            )
            fixture_only = spec.configuration.get("fixture_only") is True
            if fixture_only != (version.verification_status == "simulated_fixture"):
                raise ContractError(
                    "fixture-only projections require simulated_fixture status, and "
                    "simulated status requires a fixture-only spec"
                )
            try:
                connection.execute(
                    """
                    INSERT INTO projection_versions(
                        version_id, projection_id, source_version_id,
                        attempt_id, receipt_id, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        version.version_id,
                        version.projection_id,
                        version.source_version_id,
                        version.attempt_id,
                        version.receipt_id,
                        payload,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, "adding projection version") from exc
        return version

    def record_projection_verification(
        self, verification: ProjectionVerification
    ) -> ProjectionVerification:
        """Record the one terminal independent verification outcome for a version."""

        payload = self._payload(verification)
        with self._transaction() as connection:
            existing = self._existing_payload(
                connection,
                "projection_verifications",
                "verification_id",
                verification.verification_id,
            )
            if existing is not None:
                self._ensure_immutable(
                    existing,
                    payload,
                    f"projection verification {verification.verification_id}",
                )
                return verification
            version_row = connection.execute(
                """
                SELECT receipt_id, payload_json FROM projection_versions
                WHERE version_id = ?
                """,
                (verification.version_id,),
            ).fetchone()
            if version_row is None:
                raise ContractError("projection verification version does not exist")
            version = ProjectionVersion.from_dict(
                __import__("json").loads(str(version_row["payload_json"]))
            )
            if version.verification_status != "applied_unverified":
                raise ContractError(
                    "only an applied_unverified projection can receive independent verification"
                )
            spec_row = connection.execute(
                "SELECT payload_json FROM projection_specs WHERE projection_id = ?",
                (version.projection_id,),
            ).fetchone()
            if spec_row is None:  # pragma: no cover - protected by foreign keys
                raise ContractError("projection verification spec does not exist")
            spec = ProjectionSpec.from_dict(
                __import__("json").loads(str(spec_row["payload_json"]))
            )
            if spec.configuration.get("fixture_only") is True:
                raise ContractError("fixture-only projections cannot receive verification")
            if str(version_row["receipt_id"]) != verification.receipt_id:
                raise ContractError(
                    "projection verification receipt does not match the version receipt"
                )
            receipt_row = connection.execute(
                "SELECT payload_json FROM receipts WHERE receipt_id = ?",
                (verification.receipt_id,),
            ).fetchone()
            if receipt_row is None:  # pragma: no cover - protected by foreign keys
                raise ContractError("projection verification receipt does not exist")
            receipt = ReceiptRecord.from_dict(
                __import__("json").loads(str(receipt_row["payload_json"]))
            )
            _require_not_before(
                verification.verified_at,
                version.created_at,
                "projection verification verified_at",
            )
            _require_not_before(
                verification.verified_at,
                receipt.recorded_at,
                "projection verification verified_at",
            )
            if verification.evidence_hash.removeprefix("sha256:") != receipt.payload_sha256:
                raise ContractError(
                    "projection verification evidence_hash must identify the exact raw receipt"
                )
            try:
                connection.execute(
                    """
                    INSERT INTO projection_verifications(
                        verification_id, version_id, receipt_id, outcome, payload_json
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        verification.verification_id,
                        verification.version_id,
                        verification.receipt_id,
                        verification.outcome,
                        payload,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(
                    exc, "recording projection verification"
                ) from exc
        return verification

    def get_projection_verification(
        self, version_id: str
    ) -> ProjectionVerification | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT payload_json FROM projection_verifications
                WHERE version_id = ?
                """,
                (version_id,),
            ).fetchone()
        return self._decode(row, ProjectionVerification)  # type: ignore[return-value]

    def projection_verifications(self) -> tuple[ProjectionVerification, ...]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT payload_json FROM projection_verifications ORDER BY sequence
                """
            ).fetchall()
        return tuple(self._decode(row, ProjectionVerification) for row in rows)  # type: ignore[misc]

    def get_projection_version(self, version_id: str) -> ProjectionVersion | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM projection_versions WHERE version_id = ?",
                (version_id,),
            ).fetchone()
        return self._decode(row, ProjectionVersion)  # type: ignore[return-value]

    def projection_versions(
        self, projection_id: str | None = None
    ) -> tuple[ProjectionVersion, ...]:
        """Return every immutable projection version in append order."""

        with self._lock:
            if projection_id is None:
                rows = self._connection.execute(
                    "SELECT payload_json FROM projection_versions ORDER BY sequence"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """
                    SELECT payload_json FROM projection_versions
                    WHERE projection_id = ? ORDER BY sequence
                    """,
                    (projection_id,),
                ).fetchall()
        return tuple(self._decode(row, ProjectionVersion) for row in rows)  # type: ignore[misc]

    def projection_history(self, series_id: str) -> tuple[ProjectionVersion, ...]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT version.payload_json
                FROM projection_versions AS version
                JOIN projection_specs AS spec
                  ON spec.projection_id = version.projection_id
                WHERE spec.series_id = ? ORDER BY version.sequence
                """,
                (series_id,),
            ).fetchall()
        return tuple(self._decode(row, ProjectionVersion) for row in rows)  # type: ignore[misc]

    def active_projection_version(
        self,
        series_id: str,
        activation_scope: str = "production",
    ) -> ProjectionVersion | None:
        if activation_scope not in ACTIVATION_SCOPES:
            raise ContractError(
                f"activation_scope must be one of {sorted(ACTIVATION_SCOPES)}"
            )
        with self._lock:
            row = self._connection.execute(
                """
                SELECT version.payload_json
                FROM projection_activations AS activation
                JOIN projection_versions AS version
                  ON version.version_id = activation.version_id
                WHERE activation.series_id = ? AND activation.activation_scope = ?
                ORDER BY activation.sequence DESC
                LIMIT 1
                """,
                (series_id, activation_scope),
            ).fetchone()
        return self._decode(row, ProjectionVersion)  # type: ignore[return-value]

    def activation_history(
        self,
        series_id: str,
        activation_scope: str | None = None,
    ) -> tuple[ProjectionActivation, ...]:
        with self._lock:
            if activation_scope is None:
                rows = self._connection.execute(
                    """
                    SELECT payload_json FROM projection_activations
                    WHERE series_id = ? ORDER BY sequence
                    """,
                    (series_id,),
                ).fetchall()
            else:
                if activation_scope not in ACTIVATION_SCOPES:
                    raise ContractError(
                        f"activation_scope must be one of {sorted(ACTIVATION_SCOPES)}"
                    )
                rows = self._connection.execute(
                    """
                    SELECT payload_json FROM projection_activations
                    WHERE series_id = ? AND activation_scope = ? ORDER BY sequence
                    """,
                    (series_id, activation_scope),
                ).fetchall()
        return tuple(self._decode(row, ProjectionActivation) for row in rows)  # type: ignore[misc]

    def get_activation(self, activation_id: str) -> ProjectionActivation | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM projection_activations WHERE activation_id = ?",
                (activation_id,),
            ).fetchone()
        return self._decode(row, ProjectionActivation)  # type: ignore[return-value]

    @staticmethod
    def _activation_eligible(
        version: ProjectionVersion,
        spec: ProjectionSpec,
        verification_outcome: str | None,
        activation_scope: str,
    ) -> bool:
        if activation_scope not in ACTIVATION_SCOPES:
            raise ContractError(
                f"activation_scope must be one of {sorted(ACTIVATION_SCOPES)}"
            )
        if version.eligibility != "eligible" or version.retained_stale_rows != 0:
            return False
        fixture_only = spec.configuration.get("fixture_only") is True
        if fixture_only:
            return (
                activation_scope == "local_evaluation"
                and version.verification_status == "simulated_fixture"
                and verification_outcome is None
            )
        return (
            version.verification_status == "applied_unverified"
            and verification_outcome == "verified"
        )

    def projection_may_activate(
        self,
        version_id: str,
        activation_scope: str = "production",
    ) -> bool:
        """Evaluate activation eligibility using the independent verification event."""

        with self._lock:
            row = self._connection.execute(
                """
                SELECT version.payload_json AS version_payload,
                       spec.payload_json AS spec_payload,
                       verification.outcome AS verification_outcome
                FROM projection_versions AS version
                JOIN projection_specs AS spec
                  ON spec.projection_id = version.projection_id
                LEFT JOIN projection_verifications AS verification
                  ON verification.version_id = version.version_id
                WHERE version.version_id = ?
                """,
                (version_id,),
            ).fetchone()
        if row is None:
            raise ContractError(f"unknown projection version {version_id}")
        version = ProjectionVersion.from_dict(
            __import__("json").loads(str(row["version_payload"]))
        )
        spec = ProjectionSpec.from_dict(
            __import__("json").loads(str(row["spec_payload"]))
        )
        outcome = (
            None
            if row["verification_outcome"] is None
            else str(row["verification_outcome"])
        )
        return self._activation_eligible(version, spec, outcome, activation_scope)

    def activate(self, activation: ProjectionActivation) -> ProjectionActivation:
        payload = self._payload(activation)
        with self._transaction() as connection:
            existing = self._existing_payload(
                connection, "projection_activations", "activation_id", activation.activation_id
            )
            if existing is not None:
                self._ensure_immutable(
                    existing, payload, f"projection activation {activation.activation_id}"
                )
                return activation
            version_row = connection.execute(
                """
                SELECT version.projection_id, spec.series_id,
                       version.payload_json AS version_payload,
                       spec.payload_json AS spec_payload
                FROM projection_versions AS version
                JOIN projection_specs AS spec
                  ON spec.projection_id = version.projection_id
                WHERE version.version_id = ?
                """,
                (activation.version_id,),
            ).fetchone()
            if (
                version_row is None
                or version_row["projection_id"] != activation.projection_id
                or version_row["series_id"] != activation.series_id
            ):
                raise ContractError("activation version does not belong to the projection series")
            version = ProjectionVersion.from_dict(
                __import__("json").loads(str(version_row["version_payload"]))
            )
            spec = ProjectionSpec.from_dict(
                __import__("json").loads(str(version_row["spec_payload"]))
            )
            verification_row = connection.execute(
                """
                SELECT outcome, payload_json FROM projection_verifications
                WHERE version_id = ?
                """,
                (version.version_id,),
            ).fetchone()
            verification_outcome = (
                None
                if verification_row is None
                else str(verification_row["outcome"])
            )
            if not self._activation_eligible(
                version,
                spec,
                verification_outcome,
                activation.activation_scope,
            ):
                raise ContractError(
                    "projection version is not eligible and verified for this activation scope"
                )
            _require_not_before(
                activation.activated_at,
                version.created_at,
                "projection activation activated_at",
            )
            if verification_row is not None:
                verification = ProjectionVerification.from_dict(
                    json.loads(str(verification_row["payload_json"]))
                )
                _require_not_before(
                    activation.activated_at,
                    verification.verified_at,
                    "projection activation activated_at",
                )
            current_row = connection.execute(
                """
                SELECT version_id, payload_json FROM projection_activations
                WHERE series_id = ? AND activation_scope = ?
                ORDER BY sequence DESC LIMIT 1
                """,
                (activation.series_id, activation.activation_scope),
            ).fetchone()
            current_version_id = None if current_row is None else str(current_row["version_id"])
            if current_row is not None:
                current_activation = ProjectionActivation.from_dict(
                    json.loads(str(current_row["payload_json"]))
                )
                _require_not_before(
                    activation.activated_at,
                    current_activation.activated_at,
                    "projection activation activated_at",
                )
            if activation.previous_version_id != current_version_id:
                raise ContractError("activation previous_version_id does not match the active version")
            if activation.version_id == current_version_id:
                raise ContractError("the selected projection version is already active")
            if activation.action == "rollback":
                prior = connection.execute(
                    """
                    SELECT 1 FROM projection_activations
                    WHERE series_id = ? AND activation_scope = ?
                      AND version_id = ? LIMIT 1
                    """,
                    (
                        activation.series_id,
                        activation.activation_scope,
                        activation.version_id,
                    ),
                ).fetchone()
                if prior is None:
                    raise ContractError("rollback target was never previously active")
            connection.execute(
                """
                INSERT INTO projection_activations(
                    activation_id, series_id, projection_id, version_id,
                    previous_version_id, action, activation_scope, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activation.activation_id,
                    activation.series_id,
                    activation.projection_id,
                    activation.version_id,
                    activation.previous_version_id,
                    activation.action,
                    activation.activation_scope,
                    payload,
                ),
            )
        return activation

    def activate_version(
        self,
        series_id: str,
        version_id: str,
        *,
        activation_id: str,
        actor_id: str,
        reason: str,
        activated_at: str,
        activation_scope: str = "production",
    ) -> ProjectionActivation:
        with self._lock:
            existing = self.get_activation(activation_id)
            if existing is not None:
                return self.activate(
                    ProjectionActivation(
                        activation_id=activation_id,
                        series_id=series_id,
                        projection_id=existing.projection_id,
                        version_id=version_id,
                        previous_version_id=existing.previous_version_id,
                        activated_at=activated_at,
                        actor_id=actor_id,
                        reason=reason,
                        action="activate",
                        activation_scope=activation_scope,
                    )
                )
            version = self.get_projection_version(version_id)
            if version is None:
                raise ContractError(f"unknown projection version {version_id}")
            current = self.active_projection_version(series_id, activation_scope)
            return self.activate(
                ProjectionActivation(
                    activation_id=activation_id,
                    series_id=series_id,
                    projection_id=version.projection_id,
                    version_id=version_id,
                    previous_version_id=None if current is None else current.version_id,
                    activated_at=activated_at,
                    actor_id=actor_id,
                    reason=reason,
                    action="activate",
                    activation_scope=activation_scope,
                )
            )

    def rollback(
        self,
        series_id: str,
        version_id: str,
        *,
        activation_id: str,
        actor_id: str,
        reason: str,
        activated_at: str,
        activation_scope: str = "production",
    ) -> ProjectionActivation:
        with self._lock:
            existing = self.get_activation(activation_id)
            if existing is not None:
                return self.activate(
                    ProjectionActivation(
                        activation_id=activation_id,
                        series_id=series_id,
                        projection_id=existing.projection_id,
                        version_id=version_id,
                        previous_version_id=existing.previous_version_id,
                        activated_at=activated_at,
                        actor_id=actor_id,
                        reason=reason,
                        action="rollback",
                        activation_scope=activation_scope,
                    )
                )
            version = self.get_projection_version(version_id)
            if version is None:
                raise ContractError(f"unknown projection version {version_id}")
            current = self.active_projection_version(series_id, activation_scope)
            if current is None:
                raise ContractError("cannot roll back a projection with no active version")
            return self.activate(
                ProjectionActivation(
                    activation_id=activation_id,
                    series_id=series_id,
                    projection_id=version.projection_id,
                    version_id=version_id,
                    previous_version_id=current.version_id,
                    activated_at=activated_at,
                    actor_id=actor_id,
                    reason=reason,
                    action="rollback",
                    activation_scope=activation_scope,
                )
            )


# More explicit name for callers; retained short name keeps local usage compact.
SQLiteSourceCatalogRepository = SQLiteRepository
