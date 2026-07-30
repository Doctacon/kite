"""Immutable evidence identities for later concept and relationship work."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import re
from typing import Iterable

from kite_context.models import ContractError


_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, order=True)
class EvidenceRef:
    connection_id: str
    region: str
    namespace: str
    row_id: str
    apply_id: str
    artifact_hash: str
    content_hash: str
    source_uri: str

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if not isinstance(value, str) or not value.strip():
                raise ContractError(f"evidence {name} must be a non-empty string")
        for name in ("artifact_hash", "content_hash"):
            if _HASH.fullmatch(getattr(self, name)) is None:
                raise ContractError(
                    f"evidence {name} must be 64 lowercase hexadecimal characters"
                )


@dataclass(frozen=True)
class EvidenceSnapshot:
    snapshot_id: str
    evidence: tuple[EvidenceRef, ...]

    @classmethod
    def create(cls, evidence: Iterable[EvidenceRef]) -> "EvidenceSnapshot":
        """Freeze already verified content identities into one deterministic set."""
        ordered = tuple(sorted(set(evidence)))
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
