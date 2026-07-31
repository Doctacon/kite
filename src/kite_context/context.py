"""Immutable context proposals, review decisions, and export-only releases.

This module is deliberately provider-free.  It supplies the transactional
in-memory boundary needed by the first governed-context pilot without making
the in-memory store look like a production catalog or publisher.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import heapq
import json
import math
import re
from threading import RLock
from typing import Any, Literal

from kite_context.models import (
    ContractError,
    reject_sensitive_payload_fields,
    validate_non_secret_locator,
)
from kite_context.source_catalog import (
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


ProposalKind = Literal[
    "concept",
    "alias",
    "relationship",
    "taxonomy",
    "business_key",
    "dv_mapping",
]
ReviewOutcome = Literal["accept", "reject", "request_changes"]
GeneratorKind = Literal["human", "rule", "model"]

_PROPOSAL_KINDS = {
    "concept",
    "alias",
    "relationship",
    "taxonomy",
    "business_key",
    "dv_mapping",
}
_REVIEW_OUTCOMES = {"accept", "reject", "request_changes"}
_GENERATOR_KINDS = {"human", "rule", "model"}
_HASH = re.compile(r"[0-9a-f]{64}")
_DATABOX_POLICY_ID = "databox-pilot-v1"
_APPROVED_LOCAL_POLICY_STATUS = "approved_for_local_test"


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{name} must be a non-empty string")
    return value.strip()


def _required_hash(value: object, name: str) -> str:
    text = _required_text(value, name)
    if _HASH.fullmatch(text) is None:
        raise ContractError(f"{name} must be 64 lowercase hexadecimal characters")
    return text


def _canonical_json(value: object, name: str) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ContractError(f"{name} must contain only canonical JSON values") from exc


def _content_id(prefix: str, value: object) -> str:
    canonical = _canonical_json(value, prefix).encode()
    return f"{prefix}_{hashlib.sha256(canonical).hexdigest()}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _require_approved_fixture_policy(
    review: Mapping[str, object],
    fixture_manifest: Mapping[str, object],
) -> None:
    """Validate the policy facts instead of trusting a self-asserted flag."""

    reviewed_at = review.get("reviewed_at")
    timestamp_valid = False
    if isinstance(reviewed_at, str) and reviewed_at.strip():
        try:
            parsed = datetime.fromisoformat(reviewed_at.strip().replace("Z", "+00:00"))
        except ValueError:
            pass
        else:
            timestamp_valid = parsed.tzinfo is not None

    reviewer_id = review.get("reviewer_id")
    declarations = review.get("license_declarations")
    declarations_valid = (
        isinstance(declarations, Mapping)
        and set(declarations) == {"ebird", "gbif"}
    )
    if declarations_valid:
        declarations_valid = all(
            isinstance(source, str)
            and bool(source.strip())
            and isinstance(declaration, str)
            and bool(declaration.strip())
            and not declaration.strip().casefold().startswith("unverified")
            for source, declaration in declarations.items()
        )

    derived_approval = (
        review.get("privacy_review_status") == _APPROVED_LOCAL_POLICY_STATUS
        and review.get("license_review_status") == _APPROVED_LOCAL_POLICY_STATUS
        and isinstance(reviewer_id, str)
        and bool(reviewer_id.strip())
        and timestamp_valid
        and declarations_valid
        and canonical_json(review.get("record_licenses"))
        == canonical_json(fixture_manifest.get("record_licenses"))
    )
    if not derived_approval or review.get("approved_for_local_context") is not True:
        raise ContractError(
            "export requires a semantically approved fixture policy review"
        )


def _unique_texts(
    values: Iterable[str], name: str, *, require_one: bool = False
) -> tuple[str, ...]:
    normalized = tuple(sorted({_required_text(value, name) for value in values}))
    if require_one and not normalized:
        raise ContractError(f"{name} requires at least one value")
    return normalized


def _validate_structured_claim(kind: str, payload: Mapping[str, object]) -> None:
    """Fail closed unless a proposal governs a typed, implementation-usable claim."""

    for key in ("title", "summary"):
        _required_text(payload.get(key), f"proposal payload {key}")
    if payload.get("claim_schema_version") != 1:
        raise ContractError("proposal payload requires claim_schema_version 1")
    claim = payload.get("claim")
    if not isinstance(claim, Mapping):
        raise ContractError("proposal payload claim must be an object")
    if claim.get("claim_type") != kind:
        raise ContractError("proposal claim_type must match proposal kind")
    required_by_kind = {
        "concept": ("concept_id", "name", "definition", "source_mappings"),
        "alias": ("alias_id", "concept_id", "alias", "scope", "source_mappings"),
        "relationship": (
            "relationship_id",
            "name",
            "source_concept_id",
            "target_concept_id",
            "cardinality",
            "source_mappings",
        ),
        "taxonomy": (
            "alignment_id",
            "subject_concept_id",
            "source_value",
            "target_value",
            "match_rule",
            "source_mappings",
        ),
        "business_key": (
            "key_id",
            "concept_id",
            "expression",
            "normalization",
            "scope",
            "source_mappings",
        ),
        "dv_mapping": ("mapping_id", "components", "source_mappings"),
    }
    for key in required_by_kind[kind]:
        if key in {"source_mappings", "components"}:
            continue
        _required_text(claim.get(key), f"{kind} claim {key}")

    mappings = claim.get("source_mappings")
    if not isinstance(mappings, list) or not mappings:
        raise ContractError(f"{kind} claim requires source_mappings")
    for mapping in mappings:
        if not isinstance(mapping, Mapping):
            raise ContractError("claim source mappings must be objects")
        for key in ("source_asset_id", "path", "role"):
            _required_text(mapping.get(key), f"claim source mapping {key}")

    if kind == "dv_mapping":
        components = claim.get("components")
        if not isinstance(components, list) or not components:
            raise ContractError("Data Vault claim requires components")
        if len(components) != 1:
            raise ContractError(
                "each Data Vault proposal must govern exactly one component"
            )
        for component in components:
            if not isinstance(component, Mapping):
                raise ContractError("Data Vault components must be objects")
            for key in ("component_id", "component_type", "name"):
                _required_text(component.get(key), f"Data Vault component {key}")
            if component.get("component_type") not in {"hub", "link", "satellite"}:
                raise ContractError("Data Vault component_type must be hub, link, or satellite")
            dependency_field = {
                "hub": "business_key_proposal_id",
                "link": "relationship_proposal_id",
                "satellite": "parent_concept_id",
            }[str(component["component_type"])]
            _required_text(
                component.get(dependency_field),
                f"Data Vault {component['component_type']} {dependency_field}",
            )


@dataclass(frozen=True)
class EvidenceEnvelope:
    """One exact, durably resolvable source fragment and optional projection proof."""

    source_asset_id: str
    source_version_id: str
    projection_version_id: str | None
    connection_id: str | None
    region: str | None
    namespace: str | None
    row_id: str
    apply_id: str | None
    artifact_hash: str | None
    content_hash: str
    source_uri: str
    content_uri: str
    media_type: str
    canonicalization_version: str = "1"
    policy_version_id: str = "public"
    envelope_id: str = field(init=False)

    def __post_init__(self) -> None:
        for name in (
            "source_asset_id",
            "source_version_id",
            "row_id",
            "source_uri",
            "content_uri",
            "media_type",
            "canonicalization_version",
            "policy_version_id",
        ):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        object.__setattr__(
            self,
            "source_uri",
            validate_non_secret_locator(self.source_uri, "source_uri"),
        )
        object.__setattr__(
            self,
            "content_uri",
            validate_non_secret_locator(self.content_uri, "content_uri"),
        )
        object.__setattr__(self, "content_hash", _required_hash(self.content_hash, "content_hash"))
        projection_fields = (
            "projection_version_id",
            "connection_id",
            "region",
            "namespace",
            "apply_id",
            "artifact_hash",
        )
        present = tuple(getattr(self, name) is not None for name in projection_fields)
        if any(present) and not all(present):
            raise ContractError(
                "projection evidence requires version, connection, region, namespace, apply, and artifact together"
            )
        if all(present):
            for name in projection_fields[:-1]:
                object.__setattr__(
                    self,
                    name,
                    _required_text(getattr(self, name), name),
                )
            object.__setattr__(
                self,
                "artifact_hash",
                _required_hash(self.artifact_hash, "artifact_hash"),
            )
        object.__setattr__(self, "envelope_id", _content_id("kiteev", self._identity()))

    def _identity(self) -> dict[str, object]:
        return {
            "source_asset_id": self.source_asset_id,
            "source_version_id": self.source_version_id,
            "projection_version_id": self.projection_version_id,
            "connection_id": self.connection_id,
            "region": self.region,
            "namespace": self.namespace,
            "row_id": self.row_id,
            "apply_id": self.apply_id,
            "artifact_hash": self.artifact_hash,
            "content_hash": self.content_hash,
            "source_uri": self.source_uri,
            "content_uri": self.content_uri,
            "media_type": self.media_type,
            "canonicalization_version": self.canonicalization_version,
            "policy_version_id": self.policy_version_id,
        }

    def to_manifest(self) -> dict[str, object]:
        return {"envelope_id": self.envelope_id, **self._identity()}


@dataclass(frozen=True)
class EvidenceSelection:
    """Retrieval metadata explaining why an envelope entered a context build."""

    envelope_id: str
    retrieval_run_id: str
    query_id: str
    local_rank: int
    fused_rank: int | None = None
    rationale: str = "selected by explicit context build"
    selection_id: str = field(init=False)

    def __post_init__(self) -> None:
        for name in ("envelope_id", "retrieval_run_id", "query_id", "rationale"):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        if type(self.local_rank) is not int or self.local_rank < 1:
            raise ContractError("local_rank must be an integer >= 1")
        if self.fused_rank is not None and (
            type(self.fused_rank) is not int or self.fused_rank < 1
        ):
            raise ContractError("fused_rank must be null or an integer >= 1")
        object.__setattr__(self, "selection_id", _content_id("kitesel", self._identity()))

    def _identity(self) -> dict[str, object]:
        return {
            "envelope_id": self.envelope_id,
            "retrieval_run_id": self.retrieval_run_id,
            "query_id": self.query_id,
            "local_rank": self.local_rank,
            "fused_rank": self.fused_rank,
            "rationale": self.rationale,
        }

    def to_manifest(self) -> dict[str, object]:
        return {"selection_id": self.selection_id, **self._identity()}


@dataclass(frozen=True)
class ContextBuild:
    """An immutable, content-addressed set of evidence and selection reasons."""

    purpose: str
    envelopes: tuple[EvidenceEnvelope, ...]
    selections: tuple[EvidenceSelection, ...]
    source_version_ids: tuple[str, ...]
    projection_version_ids: tuple[str, ...]
    build_id: str

    @classmethod
    def create(
        cls,
        *,
        purpose: str,
        envelopes: Iterable[EvidenceEnvelope],
        selections: Iterable[EvidenceSelection],
    ) -> "ContextBuild":
        purpose = _required_text(purpose, "purpose")
        by_envelope = {item.envelope_id: item for item in envelopes}
        if not by_envelope:
            raise ContractError("a context build requires at least one evidence envelope")
        ordered_envelopes = tuple(by_envelope[key] for key in sorted(by_envelope))

        by_selection = {item.selection_id: item for item in selections}
        if not by_selection:
            raise ContractError("a context build requires at least one evidence selection")
        ordered_selections = tuple(by_selection[key] for key in sorted(by_selection))
        envelope_ids = set(by_envelope)
        selected_ids = {item.envelope_id for item in ordered_selections}
        unknown = selected_ids - envelope_ids
        if unknown:
            raise ContractError("evidence selections must reference envelopes in the context build")
        if envelope_ids - selected_ids:
            raise ContractError("every context-build envelope requires a selection record")

        source_version_ids = tuple(
            sorted({item.source_version_id for item in ordered_envelopes})
        )
        projection_version_ids = tuple(
            sorted(
                {
                    item.projection_version_id
                    for item in ordered_envelopes
                    if item.projection_version_id is not None
                }
            )
        )
        identity = {
            "purpose": purpose,
            "envelopes": [item.to_manifest() for item in ordered_envelopes],
            "selections": [item.to_manifest() for item in ordered_selections],
            "source_version_ids": source_version_ids,
            "projection_version_ids": projection_version_ids,
        }
        return cls(
            purpose=purpose,
            envelopes=ordered_envelopes,
            selections=ordered_selections,
            source_version_ids=source_version_ids,
            projection_version_ids=projection_version_ids,
            build_id=_content_id("kitebuild", identity),
        )

    @property
    def envelope_ids(self) -> tuple[str, ...]:
        return tuple(item.envelope_id for item in self.envelopes)

    def verify_identity(self) -> None:
        canonical = type(self).create(
            purpose=self.purpose,
            envelopes=self.envelopes,
            selections=self.selections,
        )
        if canonical != self:
            raise ContractError("context build identity does not match its canonical content")

    def to_manifest(self) -> dict[str, object]:
        return {
            "build_id": self.build_id,
            "purpose": self.purpose,
            "source_version_ids": list(self.source_version_ids),
            "projection_version_ids": list(self.projection_version_ids),
            "envelopes": [item.to_manifest() for item in self.envelopes],
            "selections": [item.to_manifest() for item in self.selections],
        }


@dataclass(frozen=True, order=True)
class ConfidenceComponent:
    name: str
    score: float
    rationale: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _required_text(self.name, "confidence component name"))
        object.__setattr__(
            self, "rationale", _required_text(self.rationale, "confidence component rationale")
        )
        if isinstance(self.score, bool) or not isinstance(self.score, int | float):
            raise ContractError("confidence component score must be a number")
        score = float(self.score)
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ContractError("confidence component score must be finite and between 0 and 1")
        object.__setattr__(self, "score", score)

    def to_manifest(self) -> dict[str, object]:
        return {"name": self.name, "score": self.score, "rationale": self.rationale}


@dataclass(frozen=True)
class ConfidenceAssessment:
    score: float
    rationale: str
    components: tuple[ConfidenceComponent, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "rationale", _required_text(self.rationale, "confidence rationale"))
        if isinstance(self.score, bool) or not isinstance(self.score, int | float):
            raise ContractError("confidence score must be a number")
        score = float(self.score)
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ContractError("confidence score must be finite and between 0 and 1")
        object.__setattr__(self, "score", score)
        components = tuple(sorted(self.components))
        if len({item.name for item in components}) != len(components):
            raise ContractError("confidence component names must be unique")
        object.__setattr__(self, "components", components)

    def to_manifest(self) -> dict[str, object]:
        return {
            "score": self.score,
            "rationale": self.rationale,
            "components": [item.to_manifest() for item in self.components],
        }


@dataclass(frozen=True)
class GeneratorIdentity:
    kind: GeneratorKind
    name: str
    version: str
    run_id: str
    configuration_hash: str

    def __post_init__(self) -> None:
        if self.kind not in _GENERATOR_KINDS:
            raise ContractError("generator kind must be human, rule, or model")
        for name in ("name", "version", "run_id"):
            object.__setattr__(self, name, _required_text(getattr(self, name), f"generator {name}"))
        object.__setattr__(
            self,
            "configuration_hash",
            _required_hash(self.configuration_hash, "generator configuration_hash"),
        )

    def to_manifest(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "name": self.name,
            "version": self.version,
            "run_id": self.run_id,
            "configuration_hash": self.configuration_hash,
        }


@dataclass(frozen=True)
class ProposalRevision:
    """One immutable semantic or implementation proposal revision."""

    proposal_id: str
    revision_number: int
    kind: ProposalKind
    payload_json: str
    context_build_id: str
    supporting_evidence: tuple[str, ...]
    contradicting_evidence: tuple[str, ...]
    generator: GeneratorIdentity
    assumptions: tuple[str, ...]
    confidence: ConfidenceAssessment
    validation_requirements: tuple[str, ...]
    dependencies: tuple[str, ...]
    expected_dependency_revisions: tuple[str, ...]
    proposal_revision_id: str

    @classmethod
    def create(
        cls,
        *,
        proposal_id: str,
        revision_number: int,
        kind: ProposalKind,
        payload: Mapping[str, object],
        context_build_id: str,
        supporting_evidence: Iterable[str],
        generator: GeneratorIdentity,
        confidence: ConfidenceAssessment,
        contradicting_evidence: Iterable[str] = (),
        assumptions: Iterable[str] = (),
        validation_requirements: Iterable[str] = (),
        dependencies: Iterable[str] = (),
        expected_dependency_revisions: Iterable[str] = (),
    ) -> "ProposalRevision":
        proposal_id = _required_text(proposal_id, "proposal_id")
        if type(revision_number) is not int or revision_number < 1:
            raise ContractError("revision_number must be an integer >= 1")
        if kind not in _PROPOSAL_KINDS:
            raise ContractError("unsupported proposal kind")
        if not isinstance(payload, Mapping) or not payload:
            raise ContractError("proposal payload must be a non-empty object")
        if not all(isinstance(key, str) and key for key in payload):
            raise ContractError("proposal payload keys must be non-empty strings")
        _validate_structured_claim(kind, payload)
        payload_json = _canonical_json(dict(payload), "proposal payload")
        context_build_id = _required_text(context_build_id, "context_build_id")
        supporting = _unique_texts(
            supporting_evidence, "supporting evidence", require_one=True
        )
        contradicting = _unique_texts(contradicting_evidence, "contradicting evidence")
        if set(supporting) & set(contradicting):
            raise ContractError("supporting and contradicting evidence must be disjoint")
        normalized_assumptions = _unique_texts(assumptions, "assumption")
        requirements = _unique_texts(validation_requirements, "validation requirement")
        if kind in {"business_key", "dv_mapping"} and not requirements:
            raise ContractError(
                "business-key and Data Vault mapping proposals require validation requirements"
            )
        normalized_dependencies = _unique_texts(dependencies, "dependency")
        dependency_revisions = _unique_texts(
            expected_dependency_revisions, "expected dependency revision"
        )
        identity = {
            "proposal_id": proposal_id,
            "revision_number": revision_number,
            "kind": kind,
            "payload": json.loads(payload_json),
            "context_build_id": context_build_id,
            "supporting_evidence": supporting,
            "contradicting_evidence": contradicting,
            "generator": generator.to_manifest(),
            "assumptions": normalized_assumptions,
            "confidence": confidence.to_manifest(),
            "validation_requirements": requirements,
            "dependencies": normalized_dependencies,
            "expected_dependency_revisions": dependency_revisions,
        }
        return cls(
            proposal_id=proposal_id,
            revision_number=revision_number,
            kind=kind,
            payload_json=payload_json,
            context_build_id=context_build_id,
            supporting_evidence=supporting,
            contradicting_evidence=contradicting,
            generator=generator,
            assumptions=normalized_assumptions,
            confidence=confidence,
            validation_requirements=requirements,
            dependencies=normalized_dependencies,
            expected_dependency_revisions=dependency_revisions,
            proposal_revision_id=_content_id("kiteprop", identity),
        )

    @property
    def payload(self) -> dict[str, object]:
        value = json.loads(self.payload_json)
        assert isinstance(value, dict)
        return value

    def verify_identity(self) -> None:
        canonical = type(self).create(
            proposal_id=self.proposal_id,
            revision_number=self.revision_number,
            kind=self.kind,
            payload=self.payload,
            context_build_id=self.context_build_id,
            supporting_evidence=self.supporting_evidence,
            contradicting_evidence=self.contradicting_evidence,
            generator=self.generator,
            assumptions=self.assumptions,
            confidence=self.confidence,
            validation_requirements=self.validation_requirements,
            dependencies=self.dependencies,
            expected_dependency_revisions=self.expected_dependency_revisions,
        )
        if canonical != self:
            raise ContractError(
                "proposal revision identity does not match its canonical content"
            )

    def to_manifest(self) -> dict[str, object]:
        return {
            "proposal_revision_id": self.proposal_revision_id,
            "proposal_id": self.proposal_id,
            "revision_number": self.revision_number,
            "kind": self.kind,
            "payload": self.payload,
            "context_build_id": self.context_build_id,
            "supporting_evidence": list(self.supporting_evidence),
            "contradicting_evidence": list(self.contradicting_evidence),
            "generator": self.generator.to_manifest(),
            "assumptions": list(self.assumptions),
            "confidence": self.confidence.to_manifest(),
            "validation_requirements": list(self.validation_requirements),
            "dependencies": list(self.dependencies),
            "expected_dependency_revisions": list(
                self.expected_dependency_revisions
            ),
        }


@dataclass(frozen=True)
class ReviewDecision:
    proposal_revision_id: str
    outcome: ReviewOutcome
    reviewer_id: str
    rationale: str
    decided_at: str
    decision_number: int
    decision_id: str

    @classmethod
    def create(
        cls,
        *,
        proposal_revision_id: str,
        outcome: ReviewOutcome,
        reviewer_id: str,
        rationale: str,
        decided_at: str,
        decision_number: int,
    ) -> "ReviewDecision":
        proposal_revision_id = _required_text(proposal_revision_id, "proposal_revision_id")
        if outcome not in _REVIEW_OUTCOMES:
            raise ContractError("review outcome must be accept, reject, or request_changes")
        reviewer_id = _required_text(reviewer_id, "reviewer_id")
        rationale = _required_text(rationale, "review rationale")
        decided_at = _required_text(decided_at, "decision timestamp")
        try:
            parsed_at = datetime.fromisoformat(decided_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ContractError("decision timestamp must be ISO 8601") from exc
        if parsed_at.tzinfo is None:
            raise ContractError("decision timestamp must include a timezone")
        if type(decision_number) is not int or decision_number < 1:
            raise ContractError("decision_number must be an integer >= 1")
        identity = {
            "proposal_revision_id": proposal_revision_id,
            "outcome": outcome,
            "reviewer_id": reviewer_id,
            "rationale": rationale,
            "decided_at": decided_at,
            "decision_number": decision_number,
        }
        return cls(
            proposal_revision_id=proposal_revision_id,
            outcome=outcome,
            reviewer_id=reviewer_id,
            rationale=rationale,
            decided_at=decided_at,
            decision_number=decision_number,
            decision_id=_content_id("kitedec", identity),
        )

    def to_manifest(self) -> dict[str, object]:
        return {
            "decision_id": self.decision_id,
            "decision_number": self.decision_number,
            "proposal_revision_id": self.proposal_revision_id,
            "outcome": self.outcome,
            "reviewer_id": self.reviewer_id,
            "rationale": self.rationale,
            "decided_at": self.decided_at,
        }

    def verify_identity(self) -> None:
        canonical = type(self).create(
            proposal_revision_id=self.proposal_revision_id,
            outcome=self.outcome,
            reviewer_id=self.reviewer_id,
            rationale=self.rationale,
            decided_at=self.decided_at,
            decision_number=self.decision_number,
        )
        if canonical != self:
            raise ContractError("review decision identity does not match its canonical content")


@dataclass(frozen=True)
class GovernedRevision:
    governed_object_id: str
    revision_number: int
    kind: ProposalKind
    payload_json: str
    proposal_revision_id: str
    context_build_id: str
    supporting_evidence: tuple[str, ...]
    contradicting_evidence: tuple[str, ...]
    validation_requirements: tuple[str, ...]
    dependencies: tuple[str, ...]
    decision_id: str
    supersedes: str | None
    governed_revision_id: str

    @classmethod
    def from_acceptance(
        cls,
        proposal: ProposalRevision,
        decision: ReviewDecision,
        *,
        supersedes: str | None,
        resolved_dependencies: Iterable[str],
    ) -> "GovernedRevision":
        if decision.outcome != "accept":
            raise ContractError("only an accepted proposal can become governed context")
        if decision.proposal_revision_id != proposal.proposal_revision_id:
            raise ContractError("decision and proposal revision do not match")
        if supersedes is not None:
            supersedes = _required_text(supersedes, "supersedes")
        dependencies = _unique_texts(
            resolved_dependencies, "resolved governed dependency"
        )
        identity = {
            "governed_object_id": proposal.proposal_id,
            "revision_number": proposal.revision_number,
            "kind": proposal.kind,
            "payload": proposal.payload,
            "proposal_revision_id": proposal.proposal_revision_id,
            "context_build_id": proposal.context_build_id,
            "supporting_evidence": proposal.supporting_evidence,
            "contradicting_evidence": proposal.contradicting_evidence,
            "validation_requirements": proposal.validation_requirements,
            "dependencies": dependencies,
            "decision_id": decision.decision_id,
            "supersedes": supersedes,
        }
        return cls(
            governed_object_id=proposal.proposal_id,
            revision_number=proposal.revision_number,
            kind=proposal.kind,
            payload_json=proposal.payload_json,
            proposal_revision_id=proposal.proposal_revision_id,
            context_build_id=proposal.context_build_id,
            supporting_evidence=proposal.supporting_evidence,
            contradicting_evidence=proposal.contradicting_evidence,
            validation_requirements=proposal.validation_requirements,
            dependencies=dependencies,
            decision_id=decision.decision_id,
            supersedes=supersedes,
            governed_revision_id=_content_id("kitegov", identity),
        )

    @property
    def payload(self) -> dict[str, object]:
        value = json.loads(self.payload_json)
        assert isinstance(value, dict)
        return value

    def to_manifest(self) -> dict[str, object]:
        return {
            "governed_revision_id": self.governed_revision_id,
            "governed_object_id": self.governed_object_id,
            "revision_number": self.revision_number,
            "kind": self.kind,
            "payload": self.payload,
            "proposal_revision_id": self.proposal_revision_id,
            "context_build_id": self.context_build_id,
            "supporting_evidence": list(self.supporting_evidence),
            "contradicting_evidence": list(self.contradicting_evidence),
            "validation_requirements": list(self.validation_requirements),
            "dependencies": list(self.dependencies),
            "decision_id": self.decision_id,
            "supersedes": self.supersedes,
        }

    def verify_identity(
        self,
        proposal: ProposalRevision,
        decision: ReviewDecision,
    ) -> None:
        canonical = type(self).from_acceptance(
            proposal,
            decision,
            supersedes=self.supersedes,
            resolved_dependencies=self.dependencies,
        )
        if canonical != self:
            raise ContractError("governed revision identity does not match its content")


@dataclass(frozen=True)
class ContextRelease:
    """A dependency-closed manifest of exact governed revisions."""

    release_name: str
    governed_revisions: tuple[GovernedRevision, ...]
    release_id: str

    @classmethod
    def create(
        cls,
        *,
        release_name: str,
        governed_revisions: Iterable[GovernedRevision],
    ) -> "ContextRelease":
        release_name = _required_text(release_name, "release_name")
        by_id = {item.governed_revision_id: item for item in governed_revisions}
        if not by_id:
            raise ContractError("a context release requires at least one governed revision")
        object_ids = [item.governed_object_id for item in by_id.values()]
        if len(set(object_ids)) != len(object_ids):
            raise ContractError("a context release may contain only one revision per governed object")

        for item in by_id.values():
            missing = set(item.dependencies) - set(by_id)
            if missing:
                raise ContractError(
                    f"context release is missing governed dependencies: {sorted(missing)}"
                )
            if item.governed_revision_id in item.dependencies:
                raise ContractError("a governed revision cannot depend on itself")

        remaining = {key: set(item.dependencies) for key, item in by_id.items()}
        dependents: dict[str, set[str]] = {key: set() for key in by_id}
        for item_id, dependencies in remaining.items():
            for dependency in dependencies:
                dependents[dependency].add(item_id)
        ready = [key for key, dependencies in remaining.items() if not dependencies]
        heapq.heapify(ready)
        ordered_ids: list[str] = []
        while ready:
            item_id = heapq.heappop(ready)
            ordered_ids.append(item_id)
            for dependent in sorted(dependents[item_id]):
                remaining[dependent].remove(item_id)
                if not remaining[dependent]:
                    heapq.heappush(ready, dependent)
        if len(ordered_ids) != len(by_id):
            raise ContractError("governed revision dependencies must be acyclic")

        ordered = tuple(by_id[item_id] for item_id in ordered_ids)
        identity = {
            "schema_version": 1,
            "release_name": release_name,
            "governed_revisions": [item.to_manifest() for item in ordered],
        }
        return cls(
            release_name=release_name,
            governed_revisions=ordered,
            release_id=_content_id("kiterel", identity),
        )

    def to_manifest(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "release_id": self.release_id,
            "release_name": self.release_name,
            "governed_revisions": [item.to_manifest() for item in self.governed_revisions],
        }

    def verify_identity(self) -> None:
        canonical = type(self).create(
            release_name=self.release_name,
            governed_revisions=self.governed_revisions,
        )
        if canonical != self:
            raise ContractError("context release identity does not match its content")


@dataclass(frozen=True)
class ExportManifest:
    """A portable local provenance closure without a publish/apply operation."""

    release_id: str
    payload_json: str
    manifest_id: str

    @classmethod
    def create(
        cls,
        release: ContextRelease,
        *,
        proposals: Iterable[ProposalRevision],
        decisions: Iterable[ReviewDecision],
        context_builds: Iterable[ContextBuild],
        catalog_provenance: Mapping[
            str, Iterable[Mapping[str, object]]
        ] | None = None,
        evidence_contents: Iterable[Mapping[str, object]] = (),
        review_proposals: Iterable[ProposalRevision] | None = None,
        review_decisions: Iterable[ReviewDecision] | None = None,
    ) -> "ExportManifest":
        release.verify_identity()
        proposal_records = tuple(proposals)
        decision_records = tuple(decisions)
        proposal_by_id = {
            item.proposal_revision_id: item for item in proposal_records
        }
        decision_by_id = {item.decision_id: item for item in decision_records}
        build_by_id = {item.build_id: item for item in context_builds}
        required_proposals = {
            item.proposal_revision_id for item in release.governed_revisions
        }
        required_decisions = {item.decision_id for item in release.governed_revisions}
        required_builds = {
            item.context_build_id for item in release.governed_revisions
        }
        if set(proposal_by_id) != required_proposals:
            raise ContractError("export proposals must exactly close the release provenance")
        if set(decision_by_id) != required_decisions:
            raise ContractError("export decisions must exactly close the release provenance")
        if set(build_by_id) != required_builds:
            raise ContractError("export builds must exactly close the release provenance")
        for governed in release.governed_revisions:
            proposal = proposal_by_id[governed.proposal_revision_id]
            decision = decision_by_id[governed.decision_id]
            proposal.verify_identity()
            decision.verify_identity()
            governed.verify_identity(proposal, decision)
            if proposal.context_build_id != governed.context_build_id:
                raise ContractError("export proposal and governed context build do not match")
            if decision.proposal_revision_id != proposal.proposal_revision_id:
                raise ContractError("export decision and proposal revision do not match")
        for build in build_by_id.values():
            build.verify_identity()

        review_proposal_by_id = {
            item.proposal_revision_id: item
            for item in (
                proposal_records if review_proposals is None else review_proposals
            )
        }
        review_decision_by_id = {
            item.decision_id: item
            for item in (
                decision_records if review_decisions is None else review_decisions
            )
        }
        if not required_proposals <= set(review_proposal_by_id):
            raise ContractError("review ledger must contain every released proposal")
        if not required_decisions <= set(review_decision_by_id):
            raise ContractError("review ledger must contain every released decision")
        for proposal in review_proposal_by_id.values():
            proposal.verify_identity()
            if proposal.context_build_id not in build_by_id:
                raise ContractError("review ledger proposals must belong to an exported build")
        decided_revisions: set[str] = set()
        for decision in review_decision_by_id.values():
            decision.verify_identity()
            if decision.proposal_revision_id not in review_proposal_by_id:
                raise ContractError("review ledger decision references an unknown proposal")
            if decision.proposal_revision_id in decided_revisions:
                raise ContractError("review ledger permits only one decision per proposal revision")
            decided_revisions.add(decision.proposal_revision_id)
        ledger_identity = {
            "schema_version": 1,
            "proposals": [
                review_proposal_by_id[key].to_manifest()
                for key in sorted(review_proposal_by_id)
            ],
            "decisions": [
                review_decision_by_id[key].to_manifest()
                for key in sorted(review_decision_by_id)
            ],
            "pending_proposal_revision_ids": sorted(
                set(review_proposal_by_id) - decided_revisions
            ),
        }
        review_ledger = {
            "review_ledger_id": _content_id("kitereview", ledger_identity),
            **ledger_identity,
        }

        known_catalog_kinds = {
            "source_systems": "system_id",
            "source_assets": "asset_id",
            "source_versions": "version_id",
            "projection_specs": "projection_id",
            "projection_attempts": "attempt_id",
            "projection_versions": "version_id",
            "projection_verifications": "verification_id",
            "projection_activations": "activation_id",
            "receipts": "receipt_id",
            "fixture_source_links": "link_id",
            "fixture_manifests": "fixture_id",
            "policy_reviews": "policy_review_id",
        }
        supplied_catalog = dict(catalog_provenance or {})
        if not supplied_catalog:
            raise ContractError(
                "export requires complete catalog provenance for every released source"
            )
        unknown_catalog_kinds = set(supplied_catalog) - set(known_catalog_kinds)
        if unknown_catalog_kinds:
            raise ContractError(
                f"unsupported export catalog provenance: {sorted(unknown_catalog_kinds)}"
            )
        catalog_by_kind: dict[str, dict[str, dict[str, object]]] = {}
        for kind, id_key in known_catalog_kinds.items():
            indexed: dict[str, dict[str, object]] = {}
            for raw_record in supplied_catalog.get(kind, ()):
                record = dict(raw_record)
                reject_sensitive_payload_fields(record, kind)
                canonical = json.loads(_canonical_json(record, kind))
                if not isinstance(canonical, dict):  # pragma: no cover - dict above
                    raise ContractError(f"{kind} records must be JSON objects")
                record_id = _required_text(canonical.get(id_key), f"{kind}.{id_key}")
                if record_id in indexed:
                    raise ContractError(f"duplicate {kind} record: {record_id}")
                indexed[record_id] = canonical
            catalog_by_kind[kind] = indexed

        envelope_by_id = {
            envelope.envelope_id: envelope
            for build in build_by_id.values()
            for envelope in build.envelopes
        }
        content_by_envelope: dict[str, dict[str, object]] = {}
        for raw_content in evidence_contents:
            content = json.loads(_canonical_json(dict(raw_content), "evidence content"))
            if not isinstance(content, dict):  # pragma: no cover - dict above
                raise ContractError("evidence content records must be JSON objects")
            envelope_id = _required_text(content.get("envelope_id"), "evidence envelope_id")
            if envelope_id in content_by_envelope:
                raise ContractError(f"duplicate evidence content: {envelope_id}")
            envelope = envelope_by_id.get(envelope_id)
            if envelope is None:
                raise ContractError("export evidence content must belong to a released build")
            if content.get("encoding") != "utf-8" or not isinstance(
                content.get("content_text"), str
            ):
                raise ContractError("export evidence content must be UTF-8 text")
            if content.get("media_type") != envelope.media_type:
                raise ContractError("export evidence media type does not match its envelope")
            actual_hash = hashlib.sha256(
                str(content["content_text"]).encode("utf-8")
            ).hexdigest()
            if actual_hash != envelope.content_hash:
                raise ContractError("export evidence bytes do not match their content hash")
            content_by_envelope[envelope_id] = content
        embedded_envelopes = {
            envelope.envelope_id
            for envelope in envelope_by_id.values()
            if envelope.content_uri.startswith("kite-content://")
        }
        if embedded_envelopes != set(content_by_envelope):
            raise ContractError(
                "kite-content evidence must have one exact portable content record"
            )

        if supplied_catalog:
            source_versions = catalog_by_kind["source_versions"]
            source_assets = catalog_by_kind["source_assets"]
            source_systems = catalog_by_kind["source_systems"]
            projection_specs = catalog_by_kind["projection_specs"]
            projection_attempts = catalog_by_kind["projection_attempts"]
            projection_versions = catalog_by_kind["projection_versions"]
            projection_verifications = catalog_by_kind[
                "projection_verifications"
            ]
            projection_activations = catalog_by_kind[
                "projection_activations"
            ]
            receipts = catalog_by_kind["receipts"]
            fixture_source_links = catalog_by_kind["fixture_source_links"]
            fixture_manifests = catalog_by_kind["fixture_manifests"]
            policy_reviews = catalog_by_kind["policy_reviews"]
            required_source_versions = {
                envelope.source_version_id for envelope in envelope_by_id.values()
            }
            if set(source_versions) != required_source_versions:
                raise ContractError("export source versions must exactly close released evidence")
            required_assets = {
                _required_text(record.get("asset_id"), "source_versions.asset_id")
                for record in source_versions.values()
            }
            if set(source_assets) != required_assets:
                raise ContractError("export source assets must exactly close source versions")
            required_systems = {
                _required_text(record.get("system_id"), "source_assets.system_id")
                for record in source_assets.values()
            }
            if set(source_systems) != required_systems:
                raise ContractError("export source systems must exactly close source assets")
            typed_systems = {
                key: SourceSystem.from_dict(value)
                for key, value in source_systems.items()
            }
            typed_assets = {
                key: SourceAsset.from_dict(value)
                for key, value in source_assets.items()
            }
            typed_source_versions = {
                key: SourceVersion.from_dict(value)
                for key, value in source_versions.items()
            }
            databox_asset_ids = {
                asset.asset_id
                for asset in typed_assets.values()
                if asset.policy_id == _DATABOX_POLICY_ID
            }
            databox_source_version_ids = {
                version.version_id
                for version in typed_source_versions.values()
                if version.asset_id in databox_asset_ids
            }
            for asset in typed_assets.values():
                if asset.system_id not in typed_systems:
                    raise ContractError("export source asset references an unknown system")
            for source_version in typed_source_versions.values():
                if source_version.asset_id not in typed_assets:
                    raise ContractError("export source version references an unknown asset")
            for envelope in envelope_by_id.values():
                source_version = typed_source_versions[envelope.source_version_id]
                if source_version.asset_id != envelope.source_asset_id:
                    raise ContractError(
                        "export evidence source asset does not match its source version"
                    )
            required_projection_versions = {
                envelope.projection_version_id
                for envelope in envelope_by_id.values()
                if envelope.projection_version_id is not None
            }
            if set(projection_versions) != required_projection_versions:
                raise ContractError(
                    "export projection versions must exactly close projected evidence"
                )
            typed_specs = {
                key: ProjectionSpec.from_dict(value)
                for key, value in projection_specs.items()
            }
            typed_attempts = {
                key: ProjectionAttempt.from_dict(value)
                for key, value in projection_attempts.items()
            }
            typed_projection_versions = {
                key: ProjectionVersion.from_dict(value)
                for key, value in projection_versions.items()
            }
            typed_verifications = {
                key: ProjectionVerification.from_dict(value)
                for key, value in projection_verifications.items()
            }
            typed_activations = {
                key: ProjectionActivation.from_dict(value)
                for key, value in projection_activations.items()
            }
            typed_receipts = {
                key: ReceiptRecord.from_dict(value)
                for key, value in receipts.items()
            }
            required_specs: set[str] = set()
            required_attempts: set[str] = set()
            required_receipts: set[str] = set()
            for projection_version in typed_projection_versions.values():
                if projection_version.source_version_id not in typed_source_versions:
                    raise ContractError("export projection references an unknown source version")
                required_specs.add(projection_version.projection_id)
                required_attempts.add(projection_version.attempt_id)
                required_receipts.add(projection_version.receipt_id)
            if set(projection_specs) != required_specs:
                raise ContractError("export projection specs must exactly close versions")
            if set(projection_attempts) != required_attempts:
                raise ContractError("export projection attempts must exactly close versions")
            if set(receipts) != required_receipts:
                raise ContractError("export receipts must exactly close projection versions")
            verification_by_version: dict[str, ProjectionVerification] = {}
            for verification in typed_verifications.values():
                if verification.version_id not in typed_projection_versions:
                    raise ContractError(
                        "export verification references an unknown projection version"
                    )
                if verification.version_id in verification_by_version:
                    raise ContractError(
                        "export permits only one terminal verification per projection version"
                    )
                verification_by_version[verification.version_id] = verification
            activated_versions: set[str] = set()
            for activation in typed_activations.values():
                version = typed_projection_versions.get(activation.version_id)
                if version is None:
                    raise ContractError(
                        "export activation references an unknown projection version"
                    )
                spec = typed_specs.get(version.projection_id)
                if spec is None or (
                    activation.projection_id != version.projection_id
                    or activation.series_id != spec.series_id
                ):
                    raise ContractError(
                        "export activation contradicts its projection version or series"
                    )
                if version.eligibility != "eligible" or version.retained_stale_rows != 0:
                    raise ContractError(
                        "export activation references an ineligible projection version"
                    )
                fixture_only = spec.configuration.get("fixture_only") is True
                if fixture_only != (
                    version.verification_status == "simulated_fixture"
                ):
                    raise ContractError(
                        "export fixture status contradicts its projection spec"
                    )
                if (
                    activation.previous_version_id is not None
                    and activation.previous_version_id not in typed_projection_versions
                ):
                    raise ContractError(
                        "export activation previous version is outside the provenance closure"
                    )
                verification = verification_by_version.get(version.version_id)
                if fixture_only and activation.activation_scope != "local_evaluation":
                    raise ContractError(
                        "fixture-only projection cannot support production activation"
                    )
                if activation.activation_scope == "production":
                    if verification is None or verification.outcome != "verified":
                        raise ContractError(
                            "production activation requires an exported verified outcome"
                        )
                elif version.verification_status == "simulated_fixture":
                    if verification is not None:
                        raise ContractError(
                            "simulated fixture activation must not fabricate verification"
                        )
                elif verification is None or verification.outcome != "verified":
                    raise ContractError(
                        "local non-simulated activation requires verified evidence"
                    )
                activated_versions.add(version.version_id)
            if activated_versions != set(typed_projection_versions):
                raise ContractError(
                    "export activations must exactly close projected evidence versions"
                )
            for version in typed_projection_versions.values():
                spec = typed_specs[version.projection_id]
                attempt = typed_attempts[version.attempt_id]
                receipt = typed_receipts[version.receipt_id]
                normalized = receipt.index_receipt
                if spec.source_version_id != version.source_version_id:
                    raise ContractError(
                        "export projection spec and version source versions do not match"
                    )
                if spec.asset_id != typed_source_versions[version.source_version_id].asset_id:
                    raise ContractError(
                        "export projection spec and source version assets do not match"
                    )
                if (
                    attempt.status != "succeeded"
                    or attempt.projection_id != version.projection_id
                    or attempt.source_version_id != version.source_version_id
                    or attempt.receipt_id != version.receipt_id
                ):
                    raise ContractError(
                        "export projection attempt does not exactly close its version"
                    )
                if (
                    receipt.projection_id != version.projection_id
                    or receipt.attempt_id != version.attempt_id
                ):
                    raise ContractError(
                        "export projection receipt does not exactly close its version"
                    )
                if (
                    attempt.plan_id != normalized.plan_id
                    or attempt.artifact_hash != normalized.artifact_hash
                ):
                    raise ContractError(
                        "export receipt plan or artifact contradicts its attempt"
                    )
                if (
                    normalized.connection_id,
                    normalized.region,
                    normalized.namespace,
                ) != (spec.connection_id, spec.region, spec.namespace):
                    raise ContractError(
                        "export receipt target contradicts its projection spec"
                    )
                expected_source = spec.configuration.get("expected_receipt_source")
                if canonical_json(expected_source) != canonical_json(
                    receipt.payload.get("source")
                ):
                    raise ContractError(
                        "export receipt source contradicts its projection spec"
                    )
                if normalized.source_kind != spec.configuration.get(
                    "expected_receipt_source_kind"
                ):
                    raise ContractError(
                        "export receipt source_kind contradicts its projection spec"
                    )
                if normalized.site_id != spec.configuration.get(
                    "expected_receipt_site_id"
                ):
                    raise ContractError(
                        "export receipt site_id contradicts its projection spec"
                    )
                expected_artifact = spec.configuration.get(
                    "expected_receipt_artifact_hash"
                )
                if expected_artifact is not None and (
                    str(expected_artifact).removeprefix("sha256:")
                    != normalized.artifact_hash.removeprefix("sha256:")
                ):
                    raise ContractError(
                        "export receipt artifact contradicts its projection spec"
                    )
                expected_embedding = spec.configuration.get("embedding")
                if expected_embedding is not None and canonical_json(
                    expected_embedding
                ) != canonical_json(normalized.to_dict()["embedding"]):
                    raise ContractError(
                        "export receipt embedding contradicts its projection spec"
                    )
                expected_ranking = spec.configuration.get("ranking")
                if expected_ranking is not None and canonical_json(
                    expected_ranking
                ) != canonical_json(normalized.ranking.to_dict()):
                    raise ContractError(
                        "export receipt ranking contradicts its projection spec"
                    )
                verification = verification_by_version.get(version.version_id)
                if verification is not None and (
                    verification.receipt_id != receipt.receipt_id
                    or verification.evidence_hash.removeprefix("sha256:")
                    != receipt.payload_sha256
                    or verification.outcome == "quarantined"
                ):
                    raise ContractError(
                        "export verification does not establish this exact receipt"
                    )
                for envelope in envelope_by_id.values():
                    if envelope.projection_version_id != version.version_id:
                        continue
                    if envelope.source_version_id != version.source_version_id:
                        raise ContractError(
                            "export evidence and projection source versions do not match"
                        )
                    if (
                        envelope.connection_id,
                        envelope.region,
                        envelope.namespace,
                        envelope.apply_id,
                        envelope.artifact_hash,
                    ) != (
                        normalized.connection_id,
                        normalized.region,
                        normalized.namespace,
                        normalized.apply_id,
                        normalized.artifact_hash,
                    ):
                        raise ContractError(
                            "export projected evidence contradicts its exact receipt"
                        )
            required_fixtures: set[str] = set()
            linked_source_versions: set[str] = set()
            for link_id, link in fixture_source_links.items():
                identity = {key: value for key, value in link.items() if key != "link_id"}
                expected_link_id = (
                    "kitefixturelink_"
                    + hashlib.sha256(
                        _canonical_json(identity, "fixture source link").encode("utf-8")
                    ).hexdigest()
                )
                if link_id != expected_link_id:
                    raise ContractError("fixture source link identity does not match its content")
                source_version_id = _required_text(
                    link.get("source_version_id"),
                    "fixture_source_links.source_version_id",
                )
                fixture_id = _required_text(
                    link.get("fixture_id"), "fixture_source_links.fixture_id"
                )
                if source_version_id not in source_versions:
                    raise ContractError("fixture source link references an unknown source version")
                if source_version_id in linked_source_versions:
                    raise ContractError("a source version may have only one exported fixture link")
                linked_source_versions.add(source_version_id)
                required_fixtures.add(fixture_id)
            if databox_source_version_ids and (
                linked_source_versions != databox_source_version_ids
            ):
                raise ContractError(
                    "Databox source versions require exact fixture provenance links"
                )
            if (
                not databox_source_version_ids
                and fixture_source_links
                and linked_source_versions != set(source_versions)
            ):
                raise ContractError(
                    "fixture source links must exactly close exported source versions"
                )
            if set(fixture_manifests) != required_fixtures:
                raise ContractError(
                    "export fixture manifests must exactly close source-version provenance"
                )
            for fixture_id, manifest in fixture_manifests.items():
                identity = {key: value for key, value in manifest.items() if key != "fixture_id"}
                expected_id = f"databox_fixture_{hashlib.sha256(_canonical_json(identity, 'fixture manifest').encode('utf-8')).hexdigest()}"
                if fixture_id != expected_id:
                    raise ContractError("fixture manifest identity does not match its content")
            reviewed_fixtures: set[str] = set()
            for policy_review_id, review in policy_reviews.items():
                policy_identity = {
                    key: value for key, value in review.items() if key != "policy_review_id"
                }
                expected_policy_id = (
                    "kitepolicy_"
                    + hashlib.sha256(
                        _canonical_json(policy_identity, "policy review").encode("utf-8")
                    ).hexdigest()
                )
                if policy_review_id != expected_policy_id:
                    raise ContractError("policy review identity does not match its content")
                fixture_id = _required_text(review.get("fixture_id"), "policy_reviews.fixture_id")
                if fixture_id not in fixture_manifests:
                    raise ContractError("policy review references an unknown fixture manifest")
                _require_approved_fixture_policy(review, fixture_manifests[fixture_id])
                if fixture_id in reviewed_fixtures:
                    raise ContractError("each fixture may have only one exported policy review")
                reviewed_fixtures.add(fixture_id)
            if reviewed_fixtures != required_fixtures:
                raise ContractError(
                    "export policy reviews must exactly close fixture manifests"
                )

        catalog_manifest = {
            kind: [indexed[key] for key in sorted(indexed)]
            for kind, indexed in catalog_by_kind.items()
        }
        payload = {
            "schema_version": 1,
            "boundary": "export_only",
            "release": release.to_manifest(),
            "provenance": {
                "context_builds": [
                    build_by_id[key].to_manifest() for key in sorted(build_by_id)
                ],
                "proposals": [
                    proposal_by_id[key].to_manifest() for key in sorted(proposal_by_id)
                ],
                "decisions": [
                    decision_by_id[key].to_manifest() for key in sorted(decision_by_id)
                ],
                "review_ledger": review_ledger,
                "catalog": catalog_manifest,
                "evidence_contents": [
                    content_by_envelope[key] for key in sorted(content_by_envelope)
                ],
            },
        }
        payload_json = _canonical_json(payload, "export manifest")
        return cls(
            release_id=release.release_id,
            payload_json=payload_json,
            manifest_id=_content_id("kiteexport", payload),
        )

    @property
    def payload(self) -> dict[str, object]:
        value = json.loads(self.payload_json)
        assert isinstance(value, dict)
        return value

    def to_manifest(self) -> dict[str, object]:
        return {"manifest_id": self.manifest_id, **self.payload}

    def to_json(self) -> str:
        return _canonical_json(self.to_manifest(), "export manifest")


class InMemoryContextRepository:
    """Thread-safe transactional repository/service for local pilot work.

    Mutating methods validate and construct all resulting immutable objects
    before committing any dictionary/list changes under one lock.  It is not a
    durable database and intentionally exposes no provider publication method.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._builds: dict[str, ContextBuild] = {}
        self._proposals: dict[str, ProposalRevision] = {}
        self._proposal_history: dict[str, list[str]] = {}
        self._decisions: dict[str, ReviewDecision] = {}
        self._decision_by_proposal_revision: dict[str, str] = {}
        self._governed: dict[str, GovernedRevision] = {}
        self._governed_history: dict[str, list[str]] = {}
        self._current_governed: dict[str, str] = {}
        self._releases: dict[str, ContextRelease] = {}
        self._next_decision_number = 1

    def save_build(self, build: ContextBuild) -> None:
        build.verify_identity()
        with self._lock:
            existing = self._builds.get(build.build_id)
            if existing is not None and existing != build:
                raise ContractError("a build_id cannot identify different context-build data")
            self._builds[build.build_id] = build

    def build(self, build_id: str) -> ContextBuild:
        with self._lock:
            try:
                return self._builds[build_id]
            except KeyError as exc:
                raise ContractError("unknown context build") from exc

    def register_proposal(self, proposal: ProposalRevision) -> None:
        proposal.verify_identity()
        with self._lock:
            build = self._builds.get(proposal.context_build_id)
            if build is None:
                raise ContractError("a proposal requires a registered context build")
            build_evidence = set(build.envelope_ids)
            referenced = set(proposal.supporting_evidence) | set(
                proposal.contradicting_evidence
            )
            if not referenced <= build_evidence:
                raise ContractError("proposal evidence must belong to its context build")
            missing_dependencies = set(proposal.dependencies) - set(
                self._proposal_history
            )
            if missing_dependencies:
                raise ContractError(
                    f"proposal has unknown proposal dependencies: {sorted(missing_dependencies)}"
                )
            if proposal.proposal_id in proposal.dependencies:
                raise ContractError(
                    "a proposal revision cannot depend on its own proposal"
                )
            expected_objects: set[str] = set()
            for revision_id in proposal.expected_dependency_revisions:
                dependency_proposal = self._proposals.get(revision_id)
                if dependency_proposal is None:
                    raise ContractError(
                        "expected dependency revisions must identify registered proposal revisions"
                    )
                if dependency_proposal.proposal_id not in proposal.dependencies:
                    raise ContractError(
                        "expected dependency revisions must belong to proposal dependencies"
                    )
                if dependency_proposal.proposal_id in expected_objects:
                    raise ContractError(
                        "only one expected revision is allowed per proposal dependency"
                    )
                expected_objects.add(dependency_proposal.proposal_id)
            if expected_objects != set(proposal.dependencies):
                raise ContractError(
                    "every proposal dependency must pin one exact proposal revision"
                )

            existing = self._proposals.get(proposal.proposal_revision_id)
            if existing is not None:
                if existing != proposal:
                    raise ContractError(
                        "a proposal_revision_id cannot identify different proposal data"
                    )
                return
            history_ids = self._proposal_history.get(proposal.proposal_id, [])
            expected_revision = len(history_ids) + 1
            if proposal.revision_number != expected_revision:
                raise ContractError(
                    f"proposal revision_number must be the next revision ({expected_revision})"
                )
            if history_ids and self._proposals[history_ids[0]].kind != proposal.kind:
                raise ContractError("a governed object's proposal kind cannot change")
            if history_ids and history_ids[-1] not in self._decision_by_proposal_revision:
                raise ContractError("the prior proposal revision must be reviewed first")

            self._proposals[proposal.proposal_revision_id] = proposal
            self._proposal_history.setdefault(proposal.proposal_id, []).append(
                proposal.proposal_revision_id
            )

    def proposal_history(self, proposal_id: str) -> tuple[ProposalRevision, ...]:
        with self._lock:
            return tuple(
                self._proposals[revision_id]
                for revision_id in self._proposal_history.get(proposal_id, ())
            )

    def decide(
        self,
        proposal_revision_id: str,
        *,
        outcome: ReviewOutcome,
        reviewer_id: str,
        rationale: str,
    ) -> ReviewDecision:
        """Atomically append a decision and, for acceptance, governed context."""

        with self._lock:
            reviewer_id = _required_text(reviewer_id, "reviewer_id")
            rationale = _required_text(rationale, "review rationale")
            proposal = self._proposals.get(proposal_revision_id)
            if proposal is None:
                raise ContractError("review requires a registered proposal revision")
            prior_decision_id = self._decision_by_proposal_revision.get(proposal_revision_id)
            if prior_decision_id is not None:
                prior = self._decisions[prior_decision_id]
                if (
                    prior.outcome == outcome
                    and prior.reviewer_id == reviewer_id
                    and prior.rationale == rationale
                ):
                    return prior
                raise ContractError("a proposal revision already has an immutable review decision")

            decision = ReviewDecision.create(
                proposal_revision_id=proposal_revision_id,
                outcome=outcome,
                reviewer_id=reviewer_id,
                rationale=rationale,
                decided_at=_utc_now(),
                decision_number=self._next_decision_number,
            )
            decision.verify_identity()
            governed: GovernedRevision | None = None
            if outcome == "accept":
                unresolved_dependencies = {
                    dependency
                    for dependency in proposal.dependencies
                    if dependency not in self._current_governed
                }
                if unresolved_dependencies:
                    raise ContractError(
                        "acceptance requires every proposal dependency to be accepted"
                    )
                expected_by_object = {
                    self._proposals[revision_id].proposal_id: revision_id
                    for revision_id in proposal.expected_dependency_revisions
                }
                stale_dependencies = {
                    dependency_id
                    for dependency_id, expected_revision in expected_by_object.items()
                    if self._governed[
                        self._current_governed[dependency_id]
                    ].proposal_revision_id
                    != expected_revision
                }
                if stale_dependencies:
                    raise ContractError(
                        "acceptance requires the reviewed dependency revisions to remain current"
                    )
                resolved_dependencies = tuple(
                    self._current_governed[dependency]
                    for dependency in proposal.dependencies
                )
                supersedes = self._current_governed.get(proposal.proposal_id)
                governed = GovernedRevision.from_acceptance(
                    proposal,
                    decision,
                    supersedes=supersedes,
                    resolved_dependencies=resolved_dependencies,
                )

            # Commit only after every acceptance invariant has passed.
            self._decisions[decision.decision_id] = decision
            self._decision_by_proposal_revision[proposal_revision_id] = decision.decision_id
            self._next_decision_number += 1
            if governed is not None:
                self._governed[governed.governed_revision_id] = governed
                self._governed_history.setdefault(governed.governed_object_id, []).append(
                    governed.governed_revision_id
                )
                self._current_governed[governed.governed_object_id] = (
                    governed.governed_revision_id
                )
            return decision

    def decision_history(self, proposal_id: str | None = None) -> tuple[ReviewDecision, ...]:
        with self._lock:
            decisions = sorted(self._decisions.values(), key=lambda item: item.decision_number)
            if proposal_id is not None:
                revision_ids = set(self._proposal_history.get(proposal_id, ()))
                decisions = [
                    item for item in decisions if item.proposal_revision_id in revision_ids
                ]
            return tuple(decisions)

    def governed_history(self, governed_object_id: str) -> tuple[GovernedRevision, ...]:
        with self._lock:
            return tuple(
                self._governed[revision_id]
                for revision_id in self._governed_history.get(governed_object_id, ())
            )

    def current_governed(self, governed_object_id: str) -> GovernedRevision | None:
        with self._lock:
            revision_id = self._current_governed.get(governed_object_id)
            return None if revision_id is None else self._governed[revision_id]

    def create_release(
        self, *, release_name: str, governed_revision_ids: Iterable[str]
    ) -> ContextRelease:
        with self._lock:
            requested_ids = tuple(sorted(set(governed_revision_ids)))
            try:
                revisions = tuple(self._governed[revision_id] for revision_id in requested_ids)
            except KeyError as exc:
                raise ContractError("context release contains an unknown governed revision") from exc
            for revision in revisions:
                if (
                    self._current_governed.get(revision.governed_object_id)
                    != revision.governed_revision_id
                ):
                    raise ContractError("new context releases may contain only current revisions")
            release = ContextRelease.create(
                release_name=release_name, governed_revisions=revisions
            )
            release.verify_identity()
            existing = self._releases.get(release.release_id)
            if existing is not None and existing != release:
                raise ContractError("a release_id cannot identify different release data")
            self._releases[release.release_id] = release
            return release

    def release(self, release_id: str) -> ContextRelease:
        with self._lock:
            try:
                return self._releases[release_id]
            except KeyError as exc:
                raise ContractError("unknown context release") from exc

    def export_release(
        self,
        release_id: str,
        *,
        catalog_provenance: Mapping[
            str, Iterable[Mapping[str, object]]
        ] | None = None,
        evidence_contents: Iterable[Mapping[str, object]] = (),
    ) -> ExportManifest:
        """Return a deterministic value; never write or invoke a target provider."""

        with self._lock:
            try:
                release = self._releases[release_id]
            except KeyError as exc:
                raise ContractError("unknown context release") from exc
            proposals = tuple(
                self._proposals[item.proposal_revision_id]
                for item in release.governed_revisions
            )
            decisions = tuple(
                self._decisions[item.decision_id]
                for item in release.governed_revisions
            )
            context_builds = tuple(
                self._builds[build_id]
                for build_id in sorted(
                    {item.context_build_id for item in release.governed_revisions}
                )
            )
            build_ids = {item.build_id for item in context_builds}
            review_proposals = tuple(
                item
                for item in self._proposals.values()
                if item.context_build_id in build_ids
            )
            review_revision_ids = {
                item.proposal_revision_id for item in review_proposals
            }
            review_decisions = tuple(
                item
                for item in self._decisions.values()
                if item.proposal_revision_id in review_revision_ids
            )
            return ExportManifest.create(
                release,
                proposals=proposals,
                decisions=decisions,
                context_builds=context_builds,
                catalog_provenance=catalog_provenance,
                evidence_contents=evidence_contents,
                review_proposals=review_proposals,
                review_decisions=review_decisions,
            )
