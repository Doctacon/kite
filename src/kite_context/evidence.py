"""Immutable evidence identities for later concept and relationship work."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import re
from typing import Iterable

from kite_context.models import ContractError, validate_non_secret_locator


_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class EvidenceRef:
    row_id: str
    content_hash: str
    source_uri: str
    connection_id: str | None = None
    region: str | None = None
    namespace: str | None = None
    apply_id: str | None = None
    artifact_hash: str | None = None

    def __post_init__(self) -> None:
        for name in ("row_id", "content_hash", "source_uri"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ContractError(f"evidence {name} must be a non-empty string")
        object.__setattr__(
            self,
            "source_uri",
            validate_non_secret_locator(self.source_uri, "evidence source_uri"),
        )
        projected = (
            self.connection_id,
            self.region,
            self.namespace,
            self.apply_id,
            self.artifact_hash,
        )
        if any(value is not None for value in projected) and not all(
            isinstance(value, str) and value.strip() for value in projected
        ):
            raise ContractError(
                "projected evidence requires connection, region, namespace, apply, and artifact"
            )
        for name in ("content_hash",):
            if _HASH.fullmatch(str(getattr(self, name))) is None:
                raise ContractError(
                    f"evidence {name} must be 64 lowercase hexadecimal characters"
                )
        if self.artifact_hash is not None and _HASH.fullmatch(self.artifact_hash) is None:
            raise ContractError(
                "evidence artifact_hash must be 64 lowercase hexadecimal characters"
            )


@dataclass(frozen=True)
class EvidenceSnapshot:
    snapshot_id: str
    evidence: tuple[EvidenceRef, ...]

    @classmethod
    def create(cls, evidence: Iterable[EvidenceRef]) -> "EvidenceSnapshot":
        """Freeze already verified content identities into one deterministic set."""
        unique = {json.dumps(asdict(item), sort_keys=True): item for item in evidence}
        ordered = tuple(unique[key] for key in sorted(unique))
        if not ordered:
            raise ContractError("an evidence snapshot requires at least one reference")
        canonical = json.dumps(
            [asdict(item) for item in ordered],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return cls(
            snapshot_id=f"kitesnap_{hashlib.sha256(canonical).hexdigest()}",
            evidence=ordered,
        )


@dataclass(frozen=True)
class Assertion:
    """A reviewable claim backed by an immutable snapshot."""

    subject: str
    predicate: str
    object: str
    snapshot_id: str
    status: str = "proposed"

    def __post_init__(self) -> None:
        if self.status not in {"proposed", "accepted", "rejected"}:
            raise ContractError("assertion status must be proposed, accepted, or rejected")
