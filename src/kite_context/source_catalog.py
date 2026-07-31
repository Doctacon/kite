"""Immutable source-catalog and projection-lifecycle records.

The records in this module deliberately describe logical sources and projection
history without importing a provider SDK.  Provider-specific execution remains
behind ports; the catalog stores only non-secret identities and evidence.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any, Mapping
from kite_context.models import (
    ContractError,
    EmbeddingContract,
    IndexReceipt,
    RankingContract,
    canonical_buoy_source,
    reject_sensitive_payload_fields,
    validate_non_secret_locator,
)


JsonValue = None | bool | int | float | str | tuple["JsonValue", ...] | Mapping[str, "JsonValue"]

COVERAGE_COMPLETENESS = frozenset({"full", "partial", "sampled", "unknown"})
SOURCE_DISPOSITIONS = frozenset(
    {"discovered", "registered", "unavailable", "intentionally_excluded", "retired"}
)
REPRODUCIBILITY_GRADES = frozenset({"immutable", "rebuildable", "observed"})
ATTEMPT_STATUSES = frozenset(
    {"requested", "planned", "applying", "succeeded", "failed", "cancelled"}
)
FINAL_ATTEMPT_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
PROJECTION_ELIGIBILITY = frozenset({"pending_review", "eligible", "ineligible"})
PROJECTION_VERIFICATION = frozenset({"applied_unverified", "simulated_fixture"})
PROJECTION_VERIFICATION_OUTCOMES = frozenset({"verified", "quarantined"})
ACTIVATION_ACTIONS = frozenset({"activate", "rollback"})
ACTIVATION_SCOPES = frozenset({"local_evaluation", "production"})

_ATTEMPT_TRANSITIONS: dict[str, frozenset[str]] = {
    "requested": frozenset({"planned", "failed", "cancelled"}),
    "planned": frozenset({"applying", "failed", "cancelled"}),
    "applying": frozenset({"succeeded", "failed", "cancelled"}),
    "succeeded": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}
_IDENTIFIER_PATTERN = re.compile(r"\S{1,255}\Z")
_HEX_64_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{name} must be a non-empty string")
    return value.strip()


def _identifier(value: object, name: str) -> str:
    text = _required_text(value, name)
    if _IDENTIFIER_PATTERN.fullmatch(text) is None:
        raise ContractError(f"{name} must be at most 255 characters and contain no whitespace")
    return text


def _non_negative_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ContractError(f"{name} must be an integer >= 0")
    return value


def _positive_int(value: object, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ContractError(f"{name} must be an integer >= 1")
    return value


def _sha256(value: object, name: str) -> str:
    text = _required_text(value, name).lower()
    digest = text.removeprefix("sha256:")
    if _HEX_64_PATTERN.fullmatch(digest) is None:
        raise ContractError(f"{name} must be a SHA-256 digest")
    return digest


def _timestamp(value: object, name: str) -> str:
    text = _required_text(value, name)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContractError(f"{name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContractError(f"{name} must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def utc_now() -> str:
    """Return a canonical UTC timestamp suitable for new catalog records."""

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_timestamp(value: object, name: str = "timestamp") -> str:
    """Validate and normalize one timezone-aware timestamp to UTC."""

    return _timestamp(value, name)


def _validate_locator(value: object, name: str) -> str:
    return validate_non_secret_locator(value, name)


def _freeze_json(value: Any, name: str) -> JsonValue:
    """Validate JSON data and recursively convert containers to immutable forms."""

    try:
        encoded = json.dumps(
            thaw_json(value), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        decoded = json.loads(encoded)
    except (TypeError, ValueError) as exc:
        raise ContractError(f"{name} must contain only finite JSON values") from exc

    def freeze(item: Any) -> JsonValue:
        if isinstance(item, dict):
            return MappingProxyType({str(key): freeze(child) for key, child in item.items()})
        if isinstance(item, list):
            return tuple(freeze(child) for child in item)
        return item

    return freeze(decoded)


def _freeze_object(value: Mapping[str, object], name: str) -> Mapping[str, JsonValue]:
    reject_sensitive_payload_fields(value, name)
    frozen = _freeze_json(value, name)
    if not isinstance(frozen, Mapping):  # pragma: no cover - type narrowing
        raise ContractError(f"{name} must be an object")
    return frozen


def thaw_json(value: JsonValue | Mapping[str, object]) -> Any:
    """Return ordinary JSON containers for serialization boundaries."""

    if isinstance(value, Mapping):
        return {str(key): thaw_json(child) for key, child in value.items()}
    if isinstance(value, tuple):
        return [thaw_json(child) for child in value]
    return value


def canonical_json(value: object) -> str:
    """Serialize JSON-compatible data deterministically."""

    return json.dumps(
        thaw_json(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def canonical_hash(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _string_tuple(values: tuple[str, ...], name: str) -> tuple[str, ...]:
    if not isinstance(values, tuple):
        values = tuple(values)
    normalized = tuple(_required_text(value, name) for value in values)
    if len(set(normalized)) != len(normalized):
        raise ContractError(f"{name} must not contain duplicates")
    return normalized


@dataclass(frozen=True)
class Coverage:
    """Evidence-backed statement of what a source or projection version covers."""

    scope: str
    completeness: str
    observed_at: str
    basis: str
    included: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    sample_size: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "scope", _required_text(self.scope, "coverage.scope"))
        if self.completeness not in COVERAGE_COMPLETENESS:
            raise ContractError(
                f"coverage.completeness must be one of {sorted(COVERAGE_COMPLETENESS)}"
            )
        object.__setattr__(
            self, "observed_at", _timestamp(self.observed_at, "coverage.observed_at")
        )
        object.__setattr__(self, "basis", _required_text(self.basis, "coverage.basis"))
        object.__setattr__(self, "included", _string_tuple(self.included, "coverage.included"))
        object.__setattr__(self, "excluded", _string_tuple(self.excluded, "coverage.excluded"))
        object.__setattr__(
            self, "limitations", _string_tuple(self.limitations, "coverage.limitations")
        )
        if self.completeness in {"partial", "sampled", "unknown"} and not self.limitations:
            raise ContractError(
                "partial, sampled, and unknown coverage must state at least one limitation"
            )
        if self.completeness == "sampled":
            if self.sample_size is None:
                raise ContractError("sampled coverage requires sample_size")
            _positive_int(self.sample_size, "coverage.sample_size")
        elif self.sample_size is not None:
            raise ContractError("sample_size is only valid for sampled coverage")

    def to_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "completeness": self.completeness,
            "observed_at": self.observed_at,
            "basis": self.basis,
            "included": list(self.included),
            "excluded": list(self.excluded),
            "limitations": list(self.limitations),
            "sample_size": self.sample_size,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "Coverage":
        return cls(
            scope=value["scope"],
            completeness=value["completeness"],
            observed_at=value["observed_at"],
            basis=value["basis"],
            included=tuple(value.get("included", ())),
            excluded=tuple(value.get("excluded", ())),
            limitations=tuple(value.get("limitations", ())),
            sample_size=value.get("sample_size"),
        )


@dataclass(frozen=True)
class SourceSystem:
    """Stable organizational identity for a source system."""

    system_id: str
    name: str
    system_kind: str
    created_at: str
    description: str = ""
    owner: str | None = None
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "system_id", _identifier(self.system_id, "system_id"))
        object.__setattr__(self, "name", _required_text(self.name, "name"))
        object.__setattr__(self, "system_kind", _identifier(self.system_kind, "system_kind"))
        object.__setattr__(self, "created_at", _timestamp(self.created_at, "created_at"))
        if self.owner is not None:
            object.__setattr__(self, "owner", _required_text(self.owner, "owner"))
        object.__setattr__(self, "metadata", _freeze_object(self.metadata, "metadata"))

    def to_dict(self) -> dict[str, object]:
        return {
            "system_id": self.system_id,
            "name": self.name,
            "system_kind": self.system_kind,
            "created_at": self.created_at,
            "description": self.description,
            "owner": self.owner,
            "metadata": thaw_json(self.metadata),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "SourceSystem":
        return cls(**dict(value))


@dataclass(frozen=True)
class SourceAsset:
    """One logical relation, corpus, document, or stream within a system."""

    asset_id: str
    system_id: str
    name: str
    asset_kind: str
    canonical_uri: str
    disposition: str
    disposition_rationale: str
    authority_scope: str
    created_at: str
    description: str = ""
    classification: str = "unclassified"
    owner: str | None = None
    steward: str | None = None
    policy_id: str = "local-evaluation"
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "asset_id", _identifier(self.asset_id, "asset_id"))
        object.__setattr__(self, "system_id", _identifier(self.system_id, "system_id"))
        object.__setattr__(self, "name", _required_text(self.name, "name"))
        object.__setattr__(self, "asset_kind", _identifier(self.asset_kind, "asset_kind"))
        object.__setattr__(
            self, "canonical_uri", _validate_locator(self.canonical_uri, "canonical_uri")
        )
        if self.disposition not in SOURCE_DISPOSITIONS:
            raise ContractError(
                f"disposition must be one of {sorted(SOURCE_DISPOSITIONS)}"
            )
        object.__setattr__(
            self,
            "disposition_rationale",
            _required_text(self.disposition_rationale, "disposition_rationale"),
        )
        object.__setattr__(
            self, "authority_scope", _required_text(self.authority_scope, "authority_scope")
        )
        object.__setattr__(self, "created_at", _timestamp(self.created_at, "created_at"))
        object.__setattr__(
            self, "classification", _identifier(self.classification, "classification")
        )
        for name in ("owner", "steward"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _required_text(value, name))
        object.__setattr__(self, "policy_id", _identifier(self.policy_id, "policy_id"))
        object.__setattr__(self, "metadata", _freeze_object(self.metadata, "metadata"))

    def to_dict(self) -> dict[str, object]:
        return {
            "asset_id": self.asset_id,
            "system_id": self.system_id,
            "name": self.name,
            "asset_kind": self.asset_kind,
            "canonical_uri": self.canonical_uri,
            "disposition": self.disposition,
            "disposition_rationale": self.disposition_rationale,
            "authority_scope": self.authority_scope,
            "created_at": self.created_at,
            "description": self.description,
            "classification": self.classification,
            "owner": self.owner,
            "steward": self.steward,
            "policy_id": self.policy_id,
            "metadata": thaw_json(self.metadata),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "SourceAsset":
        return cls(**dict(value))


@dataclass(frozen=True)
class SourceVersion:
    """Immutable observation or durable materialization of one source asset."""

    version_id: str
    asset_id: str
    observed_at: str
    content_hash: str
    durable_uri: str
    coverage: Coverage
    reproducibility: str
    acquisition_run_id: str
    schema_hash: str | None = None
    predecessor_version_id: str | None = None
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "version_id", _identifier(self.version_id, "version_id"))
        object.__setattr__(self, "asset_id", _identifier(self.asset_id, "asset_id"))
        object.__setattr__(self, "observed_at", _timestamp(self.observed_at, "observed_at"))
        object.__setattr__(self, "content_hash", _sha256(self.content_hash, "content_hash"))
        object.__setattr__(
            self, "durable_uri", _validate_locator(self.durable_uri, "durable_uri")
        )
        if not isinstance(self.coverage, Coverage):
            raise ContractError("coverage must be a Coverage record")
        if self.reproducibility not in REPRODUCIBILITY_GRADES:
            raise ContractError(
                f"reproducibility must be one of {sorted(REPRODUCIBILITY_GRADES)}"
            )
        object.__setattr__(
            self,
            "acquisition_run_id",
            _identifier(self.acquisition_run_id, "acquisition_run_id"),
        )
        if self.schema_hash is not None:
            object.__setattr__(
                self, "schema_hash", _sha256(self.schema_hash, "schema_hash")
            )
        if self.predecessor_version_id is not None:
            predecessor = _identifier(self.predecessor_version_id, "predecessor_version_id")
            if predecessor == self.version_id:
                raise ContractError("a source version cannot be its own predecessor")
            object.__setattr__(self, "predecessor_version_id", predecessor)
        object.__setattr__(self, "metadata", _freeze_object(self.metadata, "metadata"))

    def to_dict(self) -> dict[str, object]:
        return {
            "version_id": self.version_id,
            "asset_id": self.asset_id,
            "observed_at": self.observed_at,
            "content_hash": self.content_hash,
            "durable_uri": self.durable_uri,
            "coverage": self.coverage.to_dict(),
            "reproducibility": self.reproducibility,
            "acquisition_run_id": self.acquisition_run_id,
            "schema_hash": self.schema_hash,
            "predecessor_version_id": self.predecessor_version_id,
            "metadata": thaw_json(self.metadata),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "SourceVersion":
        payload = dict(value)
        coverage = payload.get("coverage")
        if isinstance(coverage, Mapping):
            payload["coverage"] = Coverage.from_dict(coverage)
        return cls(**payload)


@dataclass(frozen=True)
class ProjectionSpec:
    """Immutable desired projection and its exact non-secret physical target."""

    projection_id: str
    series_id: str
    asset_id: str
    source_version_id: str
    connection_id: str
    region: str
    namespace: str
    created_at: str
    target_kind: str = "vector_index"
    generation: int = 1
    configuration: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "projection_id", _identifier(self.projection_id, "projection_id")
        )
        object.__setattr__(self, "series_id", _identifier(self.series_id, "series_id"))
        object.__setattr__(self, "asset_id", _identifier(self.asset_id, "asset_id"))
        object.__setattr__(
            self,
            "source_version_id",
            _identifier(self.source_version_id, "source_version_id"),
        )
        object.__setattr__(
            self, "connection_id", _identifier(self.connection_id, "connection_id")
        )
        object.__setattr__(self, "region", _required_text(self.region, "region"))
        object.__setattr__(self, "namespace", _identifier(self.namespace, "namespace"))
        object.__setattr__(self, "created_at", _timestamp(self.created_at, "created_at"))
        object.__setattr__(self, "target_kind", _identifier(self.target_kind, "target_kind"))
        if self.target_kind != "vector_index":
            raise ContractError(
                "the schema-v1 projection lifecycle supports only target_kind=vector_index"
            )
        _positive_int(self.generation, "generation")
        configuration = thaw_json(_freeze_object(self.configuration, "configuration"))
        if not isinstance(configuration, dict):  # pragma: no cover - narrowed by helper
            raise ContractError("configuration must be an object")
        expected_artifact = configuration.get("expected_receipt_artifact_hash")
        if expected_artifact is None:
            raise ContractError(
                "vector_index projections require "
                "configuration.expected_receipt_artifact_hash"
            )
        if expected_artifact is not None:
            configuration["expected_receipt_artifact_hash"] = _sha256(
                expected_artifact,
                "configuration.expected_receipt_artifact_hash",
            )
        fixture_only = configuration.get("fixture_only")
        if self.target_kind == "vector_index" and type(fixture_only) is not bool:
            raise ContractError(
                "vector_index projections require configuration.fixture_only as a boolean"
            )
        embedding = configuration.get("embedding")
        if self.target_kind == "vector_index" and not isinstance(embedding, Mapping):
            raise ContractError(
                "vector_index projections require configuration.embedding"
            )
        if embedding is not None:
            if not isinstance(embedding, Mapping) or set(embedding) != {
                "model",
                "precision",
                "dimensions",
            }:
                raise ContractError(
                    "configuration.embedding fields must be exactly model, precision, and dimensions"
                )
            embedding_contract = EmbeddingContract(
                model=_required_text(
                    embedding.get("model"), "configuration.embedding.model"
                ),
                precision=_required_text(
                    embedding.get("precision"), "configuration.embedding.precision"
                ),
                dimensions=embedding.get("dimensions"),
            )
            if embedding_contract.dimensions is None:
                raise ContractError("configuration.embedding.dimensions is required")
            configuration["embedding"] = {
                "model": embedding_contract.model,
                "precision": embedding_contract.precision,
                "dimensions": embedding_contract.dimensions,
            }
        ranking = configuration.get("ranking")
        expected_ranking_fields = {
            "ranking_mode",
            "ranking_profile",
            "ranking_pool",
            "ranking_aggregation",
        }
        if self.target_kind == "vector_index" and not isinstance(ranking, Mapping):
            raise ContractError(
                "vector_index projections require configuration.ranking"
            )
        if ranking is not None:
            if not isinstance(ranking, Mapping) or set(ranking) != expected_ranking_fields:
                raise ContractError(
                    "configuration.ranking fields must match the exact ranking contract"
                )
            configuration["ranking"] = RankingContract.from_mapping(ranking).to_dict()
        expected_source = configuration.get("expected_receipt_source")
        if expected_source is not None and not isinstance(expected_source, Mapping):
            raise ContractError(
                "configuration.expected_receipt_source must be an object"
            )
        if self.target_kind == "vector_index" and expected_source is None:
            raise ContractError(
                "vector_index projections require configuration.expected_receipt_source"
            )
        if expected_source is not None:
            expected_source_kind = configuration.get(
                "expected_receipt_source_kind"
            )
            if not isinstance(expected_source_kind, str):
                raise ContractError(
                    "vector_index projections require "
                    "configuration.expected_receipt_source_kind"
                )
            expected_source_kind = _required_text(
                expected_source_kind,
                "configuration.expected_receipt_source_kind",
            )
            canonical_buoy_source(
                thaw_json(expected_source),
                projected_kind=expected_source_kind,
            )
            configuration["expected_receipt_source_kind"] = expected_source_kind
        expected_site_id = configuration.get("expected_receipt_site_id")
        if self.target_kind == "vector_index" and expected_site_id is None:
            raise ContractError(
                "vector_index projections require configuration.expected_receipt_site_id"
            )
        if expected_site_id is not None:
            configuration["expected_receipt_site_id"] = _identifier(
                expected_site_id,
                "configuration.expected_receipt_site_id",
            )
        object.__setattr__(
            self, "configuration", _freeze_object(configuration, "configuration")
        )

    @property
    def target_key(self) -> tuple[str, str, str, str]:
        return (self.target_kind, self.connection_id, self.region, self.namespace)

    @property
    def spec_hash(self) -> str:
        return canonical_hash(self.to_dict())

    def to_dict(self) -> dict[str, object]:
        return {
            "projection_id": self.projection_id,
            "series_id": self.series_id,
            "asset_id": self.asset_id,
            "source_version_id": self.source_version_id,
            "connection_id": self.connection_id,
            "region": self.region,
            "namespace": self.namespace,
            "created_at": self.created_at,
            "target_kind": self.target_kind,
            "generation": self.generation,
            "configuration": thaw_json(self.configuration),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "ProjectionSpec":
        return cls(**dict(value))


@dataclass(frozen=True)
class ProjectionAttempt:
    """Current immutable snapshot of one projection execution attempt."""

    attempt_id: str
    projection_id: str
    source_version_id: str
    idempotency_key: str
    status: str
    started_at: str
    plan_id: str | None = None
    artifact_hash: str | None = None
    receipt_id: str | None = None
    completed_at: str | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "attempt_id", _identifier(self.attempt_id, "attempt_id"))
        object.__setattr__(
            self, "projection_id", _identifier(self.projection_id, "projection_id")
        )
        object.__setattr__(
            self, "source_version_id", _identifier(self.source_version_id, "source_version_id")
        )
        object.__setattr__(
            self, "idempotency_key", _identifier(self.idempotency_key, "idempotency_key")
        )
        if self.status not in ATTEMPT_STATUSES:
            raise ContractError(f"status must be one of {sorted(ATTEMPT_STATUSES)}")
        object.__setattr__(self, "started_at", _timestamp(self.started_at, "started_at"))
        if self.plan_id is not None:
            object.__setattr__(self, "plan_id", _identifier(self.plan_id, "plan_id"))
        if self.artifact_hash is not None:
            object.__setattr__(
                self, "artifact_hash", _sha256(self.artifact_hash, "artifact_hash")
            )
        if self.receipt_id is not None:
            object.__setattr__(self, "receipt_id", _identifier(self.receipt_id, "receipt_id"))
        if self.completed_at is not None:
            object.__setattr__(
                self, "completed_at", _timestamp(self.completed_at, "completed_at")
            )
        object.__setattr__(self, "metadata", _freeze_object(self.metadata, "metadata"))
        self._validate_state()

    def _validate_state(self) -> None:
        if self.status in {"planned", "applying", "succeeded"}:
            if self.plan_id is None or self.artifact_hash is None:
                raise ContractError(f"{self.status} attempts require plan_id and artifact_hash")
        if self.status == "succeeded" and self.receipt_id is None:
            raise ContractError("succeeded attempts require receipt_id")
        if self.status in FINAL_ATTEMPT_STATUSES:
            if self.completed_at is None:
                raise ContractError(f"{self.status} attempts require completed_at")
        elif self.completed_at is not None:
            raise ContractError("non-final attempts must not have completed_at")
        if self.status == "failed":
            if self.failure_code is None or self.failure_message is None:
                raise ContractError("failed attempts require failure_code and failure_message")
        elif self.failure_code is not None or self.failure_message is not None:
            raise ContractError("failure details are only valid for failed attempts")
        if self.status != "succeeded" and self.receipt_id is not None:
            raise ContractError("receipt_id is only valid for succeeded attempts")

    def to_dict(self) -> dict[str, object]:
        return {
            "attempt_id": self.attempt_id,
            "projection_id": self.projection_id,
            "source_version_id": self.source_version_id,
            "idempotency_key": self.idempotency_key,
            "status": self.status,
            "started_at": self.started_at,
            "plan_id": self.plan_id,
            "artifact_hash": self.artifact_hash,
            "receipt_id": self.receipt_id,
            "completed_at": self.completed_at,
            "failure_code": self.failure_code,
            "failure_message": self.failure_message,
            "metadata": thaw_json(self.metadata),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "ProjectionAttempt":
        return cls(**dict(value))


def transition_attempt(
    attempt: ProjectionAttempt,
    status: str,
    *,
    at: str | None = None,
    plan_id: str | None = None,
    artifact_hash: str | None = None,
    receipt_id: str | None = None,
    failure_code: str | None = None,
    failure_message: str | None = None,
) -> ProjectionAttempt:
    """Validate and create the next immutable attempt snapshot."""

    if status not in ATTEMPT_STATUSES:
        raise ContractError(f"status must be one of {sorted(ATTEMPT_STATUSES)}")
    if status == attempt.status:
        return attempt
    if status not in _ATTEMPT_TRANSITIONS[attempt.status]:
        raise ContractError(f"cannot transition an attempt from {attempt.status} to {status}")
    timestamp = _timestamp(at or utc_now(), "transition timestamp")
    return replace(
        attempt,
        status=status,
        plan_id=plan_id if plan_id is not None else attempt.plan_id,
        artifact_hash=artifact_hash if artifact_hash is not None else attempt.artifact_hash,
        receipt_id=receipt_id,
        completed_at=timestamp if status in FINAL_ATTEMPT_STATUSES else None,
        failure_code=failure_code,
        failure_message=failure_message,
    )


@dataclass(frozen=True)
class ReceiptRecord:
    """Append-only raw and normalized receipt evidence for one attempt."""

    receipt_id: str
    projection_id: str
    attempt_id: str
    connection_id: str
    schema_version: int
    recorded_at: str
    payload_json: str
    payload_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "receipt_id", _identifier(self.receipt_id, "receipt_id"))
        object.__setattr__(
            self, "projection_id", _identifier(self.projection_id, "projection_id")
        )
        object.__setattr__(self, "attempt_id", _identifier(self.attempt_id, "attempt_id"))
        object.__setattr__(
            self, "connection_id", _identifier(self.connection_id, "connection_id")
        )
        if self.schema_version != 1:
            raise ContractError("only Buoy receipt schema version 1 is supported")
        object.__setattr__(self, "recorded_at", _timestamp(self.recorded_at, "recorded_at"))
        try:
            payload = json.loads(self.payload_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ContractError("payload_json must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ContractError("receipt payload must be a JSON object")
        canonical = canonical_json(payload)
        object.__setattr__(self, "payload_json", canonical)
        actual_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if _sha256(self.payload_sha256, "payload_sha256").removeprefix("sha256:") != actual_hash:
            raise ContractError("payload_sha256 does not match payload_json")
        object.__setattr__(self, "payload_sha256", actual_hash)
        normalized = IndexReceipt.from_buoy_apply(
            payload, connection_id=self.connection_id
        )
        if normalized.receipt_id != self.receipt_id:
            raise ContractError("receipt_id does not match the validated raw Buoy receipt")

    @property
    def payload(self) -> dict[str, object]:
        value = json.loads(self.payload_json)
        if not isinstance(value, dict):
            raise ContractError("receipt payload must be a JSON object")
        return value

    @property
    def index_receipt(self) -> IndexReceipt:
        """Return the normalized contract view derived from preserved raw evidence."""

        return IndexReceipt.from_buoy_apply(
            self.payload, connection_id=self.connection_id
        )

    @classmethod
    def from_index_receipt(
        cls,
        *,
        projection_id: str,
        attempt_id: str,
        receipt: IndexReceipt,
        recorded_at: str,
        raw_payload: Mapping[str, object],
    ) -> "ReceiptRecord":
        validated = IndexReceipt.from_buoy_apply(
            raw_payload, connection_id=receipt.connection_id
        )
        if validated != receipt:
            raise ContractError("raw receipt payload does not match its normalized receipt")
        payload_json = canonical_json(raw_payload)
        return cls(
            receipt_id=receipt.receipt_id,
            projection_id=projection_id,
            attempt_id=attempt_id,
            connection_id=receipt.connection_id,
            schema_version=1,
            recorded_at=recorded_at,
            payload_json=payload_json,
            payload_sha256=hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "receipt_id": self.receipt_id,
            "projection_id": self.projection_id,
            "attempt_id": self.attempt_id,
            "connection_id": self.connection_id,
            "schema_version": self.schema_version,
            "recorded_at": self.recorded_at,
            "payload_json": self.payload_json,
            "payload_sha256": self.payload_sha256,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "ReceiptRecord":
        return cls(**dict(value))


@dataclass(frozen=True)
class ProjectionVersion:
    """Immutable successful projection snapshot eligible for governed activation."""

    version_id: str
    projection_id: str
    source_version_id: str
    attempt_id: str
    receipt_id: str
    created_at: str
    coverage: Coverage
    eligibility: str = "pending_review"
    verification_status: str = "applied_unverified"
    eligibility_reason: str | None = None
    retained_stale_rows: int = 0
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "version_id", _identifier(self.version_id, "version_id"))
        object.__setattr__(
            self, "projection_id", _identifier(self.projection_id, "projection_id")
        )
        object.__setattr__(
            self, "source_version_id", _identifier(self.source_version_id, "source_version_id")
        )
        object.__setattr__(self, "attempt_id", _identifier(self.attempt_id, "attempt_id"))
        object.__setattr__(self, "receipt_id", _identifier(self.receipt_id, "receipt_id"))
        object.__setattr__(self, "created_at", _timestamp(self.created_at, "created_at"))
        if not isinstance(self.coverage, Coverage):
            raise ContractError("coverage must be a Coverage record")
        if self.eligibility not in PROJECTION_ELIGIBILITY:
            raise ContractError(
                f"eligibility must be one of {sorted(PROJECTION_ELIGIBILITY)}"
            )
        if self.verification_status not in PROJECTION_VERIFICATION:
            raise ContractError(
                f"verification_status must be one of {sorted(PROJECTION_VERIFICATION)}"
            )
        _non_negative_int(self.retained_stale_rows, "retained_stale_rows")
        if self.eligibility == "eligible" and self.retained_stale_rows:
            raise ContractError("a projection with retained stale rows cannot be eligible")
        if self.eligibility == "ineligible" and self.eligibility_reason is None:
            raise ContractError("ineligible projections require eligibility_reason")
        if self.eligibility_reason is not None:
            object.__setattr__(
                self,
                "eligibility_reason",
                _required_text(self.eligibility_reason, "eligibility_reason"),
            )
        object.__setattr__(self, "metadata", _freeze_object(self.metadata, "metadata"))

    @property
    def may_activate(self) -> bool:
        return self.may_activate_in("production")

    def may_activate_in(self, activation_scope: str) -> bool:
        """Return eligibility knowable from the immutable version alone.

        Real applied versions require a repository-level independent
        verification lookup.  The value object can therefore approve only a
        simulated fixture in the local-evaluation scope.
        """
        if activation_scope not in ACTIVATION_SCOPES:
            raise ContractError(
                f"activation_scope must be one of {sorted(ACTIVATION_SCOPES)}"
            )
        verification_allowed = (
            activation_scope == "local_evaluation"
            and self.verification_status == "simulated_fixture"
        )
        return (
            self.eligibility == "eligible"
            and self.retained_stale_rows == 0
            and verification_allowed
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "version_id": self.version_id,
            "projection_id": self.projection_id,
            "source_version_id": self.source_version_id,
            "attempt_id": self.attempt_id,
            "receipt_id": self.receipt_id,
            "created_at": self.created_at,
            "coverage": self.coverage.to_dict(),
            "eligibility": self.eligibility,
            "verification_status": self.verification_status,
            "eligibility_reason": self.eligibility_reason,
            "retained_stale_rows": self.retained_stale_rows,
            "metadata": thaw_json(self.metadata),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "ProjectionVersion":
        payload = dict(value)
        coverage = payload.get("coverage")
        if isinstance(coverage, Mapping):
            payload["coverage"] = Coverage.from_dict(coverage)
        return cls(**payload)


@dataclass(frozen=True)
class ProjectionVerification:
    """Independent, append-only verification outcome for one projection version.

    A successful apply receipt is necessary evidence, but it is not itself a
    Kite verification.  Production activation therefore depends on this
    separate record rather than a caller-provided flag on ``ProjectionVersion``.
    A quarantined outcome is terminal for the immutable version; retrying the
    projection creates a new version and a new verification record.
    """

    verification_id: str
    version_id: str
    receipt_id: str
    outcome: str
    verified_at: str
    verifier_id: str
    method: str
    evidence_hash: str
    rationale: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "verification_id",
            _identifier(self.verification_id, "verification_id"),
        )
        object.__setattr__(self, "version_id", _identifier(self.version_id, "version_id"))
        object.__setattr__(self, "receipt_id", _identifier(self.receipt_id, "receipt_id"))
        if self.outcome not in PROJECTION_VERIFICATION_OUTCOMES:
            raise ContractError(
                "verification outcome must be one of "
                f"{sorted(PROJECTION_VERIFICATION_OUTCOMES)}"
            )
        object.__setattr__(
            self,
            "verified_at",
            _timestamp(self.verified_at, "verified_at"),
        )
        object.__setattr__(
            self,
            "verifier_id",
            _identifier(self.verifier_id, "verifier_id"),
        )
        object.__setattr__(self, "method", _identifier(self.method, "method"))
        object.__setattr__(
            self,
            "evidence_hash",
            _sha256(self.evidence_hash, "evidence_hash"),
        )
        object.__setattr__(
            self,
            "rationale",
            _required_text(self.rationale, "rationale"),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "verification_id": self.verification_id,
            "version_id": self.version_id,
            "receipt_id": self.receipt_id,
            "outcome": self.outcome,
            "verified_at": self.verified_at,
            "verifier_id": self.verifier_id,
            "method": self.method,
            "evidence_hash": self.evidence_hash,
            "rationale": self.rationale,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "ProjectionVerification":
        return cls(**dict(value))


@dataclass(frozen=True)
class ProjectionActivation:
    """Append-only event selecting an active projection version."""

    activation_id: str
    series_id: str
    projection_id: str
    version_id: str
    activated_at: str
    actor_id: str
    reason: str
    action: str = "activate"
    activation_scope: str = "production"
    previous_version_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "activation_id", _identifier(self.activation_id, "activation_id")
        )
        object.__setattr__(self, "series_id", _identifier(self.series_id, "series_id"))
        object.__setattr__(
            self, "projection_id", _identifier(self.projection_id, "projection_id")
        )
        object.__setattr__(self, "version_id", _identifier(self.version_id, "version_id"))
        object.__setattr__(
            self, "activated_at", _timestamp(self.activated_at, "activated_at")
        )
        object.__setattr__(self, "actor_id", _identifier(self.actor_id, "actor_id"))
        object.__setattr__(self, "reason", _required_text(self.reason, "reason"))
        if self.action not in ACTIVATION_ACTIONS:
            raise ContractError(f"action must be one of {sorted(ACTIVATION_ACTIONS)}")
        if self.activation_scope not in ACTIVATION_SCOPES:
            raise ContractError(
                f"activation_scope must be one of {sorted(ACTIVATION_SCOPES)}"
            )
        if self.previous_version_id is not None:
            object.__setattr__(
                self,
                "previous_version_id",
                _identifier(self.previous_version_id, "previous_version_id"),
            )
        if self.action == "rollback":
            if self.previous_version_id is None:
                raise ContractError("rollback requires previous_version_id")
            if self.previous_version_id == self.version_id:
                raise ContractError("rollback must select a different version")

    def to_dict(self) -> dict[str, object]:
        return {
            "activation_id": self.activation_id,
            "series_id": self.series_id,
            "projection_id": self.projection_id,
            "version_id": self.version_id,
            "activated_at": self.activated_at,
            "actor_id": self.actor_id,
            "reason": self.reason,
            "action": self.action,
            "activation_scope": self.activation_scope,
            "previous_version_id": self.previous_version_id,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "ProjectionActivation":
        return cls(**dict(value))
