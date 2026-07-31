"""Validated contracts at the Buoy-to-Kite boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any, Mapping
from urllib.parse import parse_qsl, unquote, urlsplit


class ContractError(ValueError):
    """Raised when external state does not satisfy a Kite contract."""


_SENSITIVE_LOCATOR_KEY = re.compile(
    r"(?:^|[_-])(?:api[_-]?key|access[_-]?key|private[_-]?key|auth|"
    r"authorization|bearer|credential|password|secret|session|signature|sig|"
    r"token|sas)(?:$|[_-])",
    re.IGNORECASE,
)


def sensitive_field_name(value: object) -> bool:
    """Return whether a snake, kebab, or camel-case key implies secret material."""

    key = str(value)
    normalized = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", key)
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", normalized)
    normalized = normalized.casefold().replace("-", "_")
    return _SENSITIVE_LOCATOR_KEY.search(normalized) is not None


def reject_sensitive_payload_fields(value: object, path: str = "payload") -> None:
    """Reject unknown fields whose names imply that raw secret material is present."""

    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = str(raw_key)
            if sensitive_field_name(key):
                raise ContractError(f"{path}.{key} may contain secret material")
            reject_sensitive_payload_fields(child, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            reject_sensitive_payload_fields(child, f"{path}[{index}]")
    elif isinstance(value, str) and urlsplit(value).scheme:
        _reject_locator_credentials(value, path)


def _reject_locator_credentials(uri: str, name: str, *, _depth: int = 0) -> None:
    if _depth > 4:
        raise ContractError(f"{name} contains excessively nested locators")
    parsed = urlsplit(uri)
    if parsed.username is not None or parsed.password is not None:
        raise ContractError(f"{name} must not contain credentials")
    for component in (parsed.query, parsed.fragment):
        decoded = unquote(component)
        pairs = parse_qsl(decoded, keep_blank_values=True)
        candidate_keys = [key for key, _ in pairs]
        if decoded and not pairs:
            candidate_keys.append(decoded.split("=", 1)[0])
        if any(sensitive_field_name(key) for key in candidate_keys):
            raise ContractError(f"{name} must not contain credential parameters")
        nested_values = [value for _key, value in pairs]
        if urlsplit(decoded).scheme:
            nested_values.append(decoded)
        for nested in nested_values:
            candidate = unquote(nested)
            if candidate != uri and urlsplit(candidate).scheme:
                _reject_locator_credentials(candidate, name, _depth=_depth + 1)
    nested_path = unquote(parsed.path)
    if "://" in nested_path and urlsplit(nested_path).scheme:
        _reject_locator_credentials(nested_path, name, _depth=_depth + 1)


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{name} must be a non-empty string")
    return value.strip()


def validate_non_secret_locator(value: object, name: str) -> str:
    """Validate an absolute locator whose userinfo/query/fragment carry no credentials."""

    text = _required_text(value, name)
    if not urlsplit(text).scheme:
        raise ContractError(f"{name} must be an absolute, non-secret locator")
    _reject_locator_credentials(text, name)
    return text


def _required_int(value: object, name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ContractError(f"{name} must be an integer >= {minimum}")
    return value


def _required_hash(value: object, name: str, *, length: int = 64) -> str:
    text = _required_text(value, name)
    if re.fullmatch(rf"[0-9a-f]{{{length}}}", text) is None:
        raise ContractError(f"{name} must be {length} lowercase hexadecimal characters")
    return text


@dataclass(frozen=True)
class EmbeddingContract:
    model: str
    precision: str
    dimensions: int | None = None

    def __post_init__(self) -> None:
        _required_text(self.model, "embedding.model")
        if self.precision not in {"float32", "float16"}:
            raise ContractError("embedding.precision must be float32 or float16")
        if self.dimensions is not None:
            _required_int(self.dimensions, "embedding.dimensions", minimum=1)


@dataclass(frozen=True)
class RankingContract:
    mode: str
    profile: str
    pool: int
    aggregation: str

    def __post_init__(self) -> None:
        if self.mode not in {"file", "page", "chunk"}:
            raise ContractError("ranking.mode must be file, page, or chunk")
        if self.profile not in {"repo_code", "none"}:
            raise ContractError("ranking.profile must be repo_code or none")
        _required_int(self.pool, "ranking.pool", minimum=1)
        if self.aggregation not in {"max", "adaptive_sum_3", "capped_sum_3"}:
            raise ContractError(
                "ranking.aggregation must be max, adaptive_sum_3, or capped_sum_3"
            )

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "RankingContract":
        return cls(
            mode=_required_text(payload.get("ranking_mode"), "ranking.ranking_mode"),
            profile=_required_text(
                payload.get("ranking_profile"), "ranking.ranking_profile"
            ),
            pool=_required_int(payload.get("ranking_pool"), "ranking.ranking_pool", minimum=1),
            aggregation=_required_text(
                payload.get("ranking_aggregation"), "ranking.ranking_aggregation"
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "ranking_mode": self.mode,
            "ranking_profile": self.profile,
            "ranking_pool": self.pool,
            "ranking_aggregation": self.aggregation,
        }


@dataclass(frozen=True, order=True)
class IndexLocator:
    """A non-secret identity for one provider account/region/namespace."""

    connection_id: str
    region: str
    namespace: str

    def __post_init__(self) -> None:
        _required_text(self.connection_id, "connection_id")
        _required_text(self.region, "region")
        _required_text(self.namespace, "namespace")


def canonical_buoy_source(source: object, *, projected_kind: str) -> str:
    """Validate and canonicalize the explicit source in a Buoy receipt contract."""
    if not isinstance(source, Mapping):
        raise ContractError("source must be an object")
    required = {"kind", "uri", "title", "attributes"}
    if set(source) != required:
        raise ContractError(f"source fields must be exactly {sorted(required)}")
    for key in ("kind", "uri", "title"):
        _required_text(source.get(key), f"source.{key}")
    if not isinstance(source.get("attributes"), Mapping):
        raise ContractError("source.attributes must be an object")
    kind = str(source["kind"])
    expected_projection = {
        "website": "website",
        "github_repo": "github_repo",
        "local_file": "document",
        "pdf": "document",
        "duckdb_relation": "database",
        "bigquery_relation": "database",
        "snowflake_relation": "database",
    }.get(kind)
    if expected_projection is None or projected_kind != expected_projection:
        raise ContractError("source.kind contradicts source_kind")
    uri = str(source["uri"])
    parsed = urlsplit(uri)
    _reject_locator_credentials(uri, "source.uri")
    attributes = source["attributes"]
    assert isinstance(attributes, Mapping)
    if kind == "website":
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ContractError("website source.uri must be an absolute HTTP(S) URL")
        if attributes:
            raise ContractError("website source.attributes must be empty")
    elif kind == "github_repo":
        required = {
            "repo_full_name",
            "repo_owner",
            "repo_name",
            "repo_ref",
            "commit_sha",
            "repo_subdir",
        }
        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise ContractError("github_repo source.uri must be an HTTPS github.com URL")
        if set(attributes) != required:
            raise ContractError(f"github_repo attributes must be exactly {sorted(required)}")
        for key in required - {"repo_subdir", "commit_sha"}:
            _required_text(attributes.get(key), f"source.attributes.{key}")
        _required_hash(
            attributes.get("commit_sha"), "source.attributes.commit_sha", length=40
        )
        subdir = attributes.get("repo_subdir")
        if subdir is not None and (not isinstance(subdir, str) or not subdir.strip()):
            raise ContractError("source.attributes.repo_subdir must be null or non-empty")
    elif kind in {"local_file", "pdf"}:
        prefix = "file" if kind == "local_file" else "pdf"
        required = {"filename", "sha256", "source_id"}
        if kind == "local_file":
            required.add("extension")
        if parsed.scheme != prefix:
            raise ContractError(f"{kind} source.uri must use the {prefix} scheme")
        if set(attributes) != required:
            raise ContractError(f"{kind} attributes must be exactly {sorted(required)}")
        for key in required - {"sha256"}:
            _required_text(attributes.get(key), f"source.attributes.{key}")
        _required_hash(attributes.get("sha256"), "source.attributes.sha256")
    else:
        backend = kind.removesuffix("_relation")
        required = {"database_backend", "database_source_id", "database_relation"}
        if parsed.scheme != backend:
            raise ContractError(f"{kind} source.uri must use the {backend} scheme")
        if set(attributes) != required:
            raise ContractError(f"{kind} attributes must be exactly {sorted(required)}")
        for key in required:
            _required_text(attributes.get(key), f"source.attributes.{key}")
        if attributes["database_backend"] != backend:
            raise ContractError("database source kind and backend disagree")
    try:
        return json.dumps(source, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ContractError("source must contain only JSON values") from exc


@dataclass(frozen=True)
class IndexReceipt:
    """Proof that Buoy applied one reviewed source index."""

    locator: IndexLocator
    source_kind: str
    source_document: str
    site_id: str
    plan_id: str
    apply_id: str
    artifact_hash: str
    embedding: EmbeddingContract
    ranking: RankingContract
    rows_upserted: int
    rows_deleted: int
    stale_rows_retained: int

    @classmethod
    def from_buoy_apply(
        cls,
        payload: Mapping[str, Any],
        *,
        connection_id: str,
    ) -> "IndexReceipt":
        reject_sensitive_payload_fields(payload, "receipt")
        if payload.get("receipt_schema_version") != 1:
            raise ContractError("unsupported or missing Buoy receipt_schema_version")
        if payload.get("command") != "apply" or payload.get("approved") is not True:
            raise ContractError("a Kite receipt requires a successful approved Buoy apply")
        if payload.get("state_updated") is not True:
            raise ContractError("the Buoy apply receipt must prove local state was updated")
        if payload.get("content_applied") is not True:
            raise ContractError("the Buoy apply receipt must prove content was applied")
        if payload.get("dry_run") is not False:
            raise ContractError("a Kite receipt cannot come from a dry run")
        if payload.get("artifact_verified") is not True:
            raise ContractError("the Buoy apply receipt must prove the artifact was verified")
        if type(payload.get("delete_stale")) is not bool:
            raise ContractError("the Buoy apply receipt must declare delete_stale")
        source_kind = _required_text(payload.get("source_kind"), "source_kind")
        source_document = canonical_buoy_source(
            payload.get("source"), projected_kind=source_kind
        )
        ranking = payload.get("ranking")
        if not isinstance(ranking, Mapping):
            raise ContractError("ranking must be an object")
        dimensions = _required_int(
            payload.get("vector_dimensions"), "vector_dimensions", minimum=1
        )
        return cls(
            locator=IndexLocator(
                connection_id=_required_text(connection_id, "connection_id"),
                namespace=_required_text(payload.get("namespace"), "namespace"),
                region=_required_text(payload.get("region"), "region"),
            ),
            source_kind=source_kind,
            source_document=source_document,
            site_id=_required_text(payload.get("site_id"), "site_id"),
            plan_id=_required_text(payload.get("plan_id"), "plan_id"),
            apply_id=_required_text(payload.get("apply_id"), "apply_id"),
            artifact_hash=_required_hash(payload.get("artifact_hash"), "artifact_hash"),
            embedding=EmbeddingContract(
                model=_required_text(payload.get("embedding_model"), "embedding_model"),
                precision=_required_text(
                    payload.get("embedding_precision"), "embedding_precision"
                ),
                dimensions=dimensions,
            ),
            ranking=RankingContract.from_mapping(ranking),
            rows_upserted=_required_int(payload.get("rows_upserted"), "rows_upserted"),
            rows_deleted=_required_int(payload.get("rows_deleted"), "rows_deleted"),
            stale_rows_retained=_required_int(
                payload.get("stale_rows_retained"), "stale_rows_retained"
            ),
        )

    @property
    def namespace(self) -> str:
        return self.locator.namespace

    @property
    def region(self) -> str:
        return self.locator.region

    @property
    def connection_id(self) -> str:
        return self.locator.connection_id

    @property
    def source(self) -> dict[str, object]:
        return json.loads(self.source_document)

    @property
    def source_uri(self) -> str:
        return str(self.source["uri"])

    @property
    def receipt_id(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode()
        return f"kitereceipt_{hashlib.sha256(payload).hexdigest()}"

    def to_dict(self) -> dict[str, object]:
        return {
            "namespace": self.namespace,
            "region": self.region,
            "connection_id": self.connection_id,
            "source_kind": self.source_kind,
            "source": self.source,
            "site_id": self.site_id,
            "plan_id": self.plan_id,
            "apply_id": self.apply_id,
            "artifact_hash": self.artifact_hash,
            "embedding": {
                "model": self.embedding.model,
                "precision": self.embedding.precision,
                "dimensions": self.embedding.dimensions,
            },
            "ranking": self.ranking.to_dict(),
            "rows_upserted": self.rows_upserted,
            "rows_deleted": self.rows_deleted,
            "stale_rows_retained": self.stale_rows_retained,
        }


@dataclass(frozen=True)
class CorpusCard:
    """Kite's routable description of one externally managed search index."""

    receipt: IndexReceipt
    title: str
    summary: str
    aliases: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    enabled: bool = True
    metadata: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _required_text(self.title, "title")
        _required_text(self.summary, "summary")

    @property
    def namespace(self) -> str:
        return self.receipt.namespace

    @property
    def locator(self) -> IndexLocator:
        return self.receipt.locator

    @property
    def descriptors(self) -> tuple[str, ...]:
        return (self.title, *self.aliases, *self.tags)

    def to_dict(self) -> dict[str, object]:
        return {
            "receipt_id": self.receipt.receipt_id,
            "connection_id": self.receipt.connection_id,
            "namespace": self.namespace,
            "title": self.title,
            "summary": self.summary,
            "aliases": list(self.aliases),
            "tags": list(self.tags),
            "enabled": self.enabled,
            "metadata": dict(self.metadata),
            "receipt": self.receipt.to_dict(),
        }
