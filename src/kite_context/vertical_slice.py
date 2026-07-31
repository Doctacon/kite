"""Integrated provider-free governed-context vertical slice.

This module composes the bounded Databox fixture, durable local catalog,
projection receipts, content-addressed evidence, atomic review, workbench state,
and export-only release. It intentionally has no provider or publication port.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from threading import RLock
from typing import Mapping

from kite_context.context import (
    ConfidenceAssessment,
    ConfidenceComponent,
    ContextBuild,
    ContextRelease,
    EvidenceEnvelope,
    EvidenceSelection,
    ExportManifest,
    GeneratorIdentity,
    GovernedRevision,
    InMemoryContextRepository,
    ProposalRevision,
    ReviewDecision,
)
from kite_context.models import ContractError
from kite_context.databox_pilot import (
    TRANSFORM_VERSION,
    DIRECT_GBIF_NAMESPACE,
    DataboxPilotFixture,
    DocumentRecord,
    FixtureBuoyAdapter,
    PilotProposal,
    PilotRehearsal,
    build_ebird_fixture_apply_payload,
    materialize_fixture,
    materialize_gbif_sqlite,
    run_provider_free_rehearsal,
    verify_materialized_fixture,
    verify_gbif_sqlite,
)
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
)
from kite_context.storage import SQLiteRepository
from kite_context.workbench import (
    ContextBuild as WorkbenchContextBuild,
    ReviewProposal,
    WorkbenchEvidence,
    WorkbenchRelease,
    WorkbenchSource,
    WorkbenchState,
)


_TRAILING_AUTHORSHIP = re.compile(r"\s+\([^()]*\)\s*$")
_PILOT_CATALOG_DEFINITION_AT = "2026-07-31T00:00:00Z"
_PILOT_MAPPING_PATHS = frozenset(
    {
        "ebird_document.json#/content",
        "gbif_documents.document_id",
        "gbif_documents.content",
    }
)


@dataclass(frozen=True)
class CatalogSlice:
    systems: tuple[SourceSystem, ...]
    assets: tuple[SourceAsset, ...]
    source_versions: tuple[SourceVersion, ...]
    projection_specs: tuple[ProjectionSpec, ...]
    projection_attempts: tuple[ProjectionAttempt, ...]
    receipts: tuple[ReceiptRecord, ...]
    projection_versions: tuple[ProjectionVersion, ...]
    projection_verifications: tuple[ProjectionVerification, ...]
    activations: tuple[ProjectionActivation, ...]
    repository_path: Path


@dataclass(frozen=True)
class GovernedPilotResult:
    rehearsal: PilotRehearsal
    catalog: CatalogSlice
    context_build: ContextBuild
    proposals: tuple[ProposalRevision, ...]
    decisions: tuple[ReviewDecision, ...]
    governed_revisions: tuple[GovernedRevision, ...]
    release: ContextRelease
    export: ExportManifest
    workbench: WorkbenchState
    artifact_paths: tuple[Path, ...]
    evidence_contents: Mapping[str, str]


@dataclass
class GovernedReviewSession:
    """One local review session backed by immutable context decisions."""

    rehearsal: PilotRehearsal
    catalog: CatalogSlice
    context_build: ContextBuild
    proposals: tuple[ProposalRevision, ...]
    repository: InMemoryContextRepository
    workbench: WorkbenchState
    artifact_paths: tuple[Path, ...]
    evidence_contents: Mapping[str, str]
    release_name: str = "databox-birds-provider-free-v1"
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def decide(
        self,
        proposal_id: str,
        action: str,
        rationale: str,
        *,
        reviewer_id: str,
    ) -> ReviewProposal:
        """Record one real governed decision and mirror it into the UI state."""

        with self._lock:
            return self._decide_unlocked(
                proposal_id,
                action,
                rationale,
                reviewer_id=reviewer_id,
            )

    def _decide_unlocked(
        self,
        proposal_id: str,
        action: str,
        rationale: str,
        *,
        reviewer_id: str,
    ) -> ReviewProposal:

        outcomes = {
            "accept": "accept",
            "needs_changes": "request_changes",
            "reject": "reject",
        }
        try:
            outcome = outcomes[action]
        except KeyError as exc:
            raise ValueError(f"unsupported review action: {action!r}") from exc
        try:
            proposal = next(item for item in self.proposals if item.proposal_id == proposal_id)
        except StopIteration as exc:
            raise KeyError(f"unknown proposal: {proposal_id}") from exc
        if proposal_id not in self.workbench.proposals:
            raise RuntimeError("governance proposal is missing from the workbench projection")
        prior = self.workbench.proposals[proposal_id]
        decision = self.repository.decide(
            proposal.proposal_revision_id,
            outcome=outcome,  # type: ignore[arg-type]
            reviewer_id=reviewer_id,
            rationale=rationale,
        )
        reviewed = self.workbench.reflect_decision(
            proposal_id,
            action,
            rationale=decision.rationale,
            decision_id=decision.decision_id,
            reviewer_id=decision.reviewer_id,
            decided_at=decision.decided_at,
        )
        if (
            prior.decision_id == reviewed.decision_id
            and prior.status == reviewed.status
            and prior.decision_rationale == reviewed.decision_rationale
        ):
            return reviewed
        has_accepted = any(
            item.status == "accepted" for item in self.workbench.proposals.values()
        )
        self.workbench.releases = {
            release_id: replace(
                release,
                status=(
                    "stale_after_review"
                    if release.status == "export_ready"
                    else (
                        "ready_for_local_export"
                        if has_accepted and release.status != "stale_after_review"
                        else release.status
                    )
                ),
                validation_status=(
                    "accepted_subset_ready"
                    if has_accepted
                    and release.status not in {"export_ready", "stale_after_review"}
                    else release.validation_status
                ),
            )
            for release_id, release in self.workbench.releases.items()
        }
        return reviewed

    def governed_revisions(self) -> tuple[GovernedRevision, ...]:
        with self._lock:
            return tuple(
                governed
                for proposal in self.proposals
                if (
                    governed := self.repository.current_governed(
                        proposal.proposal_id
                    )
                )
                is not None
            )

    def _verify_catalog_snapshot_unlocked(self) -> None:
        """Require the durable SQLite catalog to equal the session closure."""

        try:
            with SQLiteRepository(self.catalog.repository_path) as repository:
                repository.verify_integrity()
                source_versions = tuple(
                    version
                    for asset in self.catalog.assets
                    for version in repository.source_version_history(asset.asset_id)
                )
                activations = tuple(
                    activation
                    for series_id in dict.fromkeys(
                        spec.series_id for spec in self.catalog.projection_specs
                    )
                    for activation in repository.activation_history(series_id)
                )
                observed = (
                    repository.source_systems(),
                    repository.source_assets(),
                    source_versions,
                    repository.projection_specs(),
                    repository.projection_attempts(),
                    repository.receipts(),
                    repository.projection_versions(),
                    repository.projection_verifications(),
                    activations,
                )
        except (ContractError, OSError, sqlite3.DatabaseError) as exc:
            raise RuntimeError(f"the durable source catalog could not be verified: {exc}") from exc
        expected = (
            self.catalog.systems,
            self.catalog.assets,
            self.catalog.source_versions,
            self.catalog.projection_specs,
            self.catalog.projection_attempts,
            self.catalog.receipts,
            self.catalog.projection_versions,
            self.catalog.projection_verifications,
            self.catalog.activations,
        )
        if observed != expected:
            raise RuntimeError(
                "the durable source catalog no longer matches the prepared session"
            )

    def _build_export_unlocked(self) -> tuple[ContextRelease, ExportManifest]:
        self.rehearsal.fixture.require_policy_approval()
        self._verify_catalog_snapshot_unlocked()
        verify_materialized_fixture(
            self.rehearsal.fixture,
            self.artifact_paths[:3],
        )
        verify_gbif_sqlite(
            self.rehearsal.fixture,
            self.artifact_paths[3],
        )
        governed = self.governed_revisions()
        release = self.repository.create_release(
            release_name=self.release_name,
            governed_revision_ids=(item.governed_revision_id for item in governed),
        )
        export = self.repository.export_release(
            release.release_id,
            catalog_provenance={
                "source_systems": tuple(item.to_dict() for item in self.catalog.systems),
                "source_assets": tuple(item.to_dict() for item in self.catalog.assets),
                "source_versions": tuple(
                    item.to_dict() for item in self.catalog.source_versions
                ),
                "projection_specs": tuple(
                    item.to_dict() for item in self.catalog.projection_specs
                ),
                "projection_attempts": tuple(
                    item.to_dict() for item in self.catalog.projection_attempts
                ),
                "projection_versions": tuple(
                    item.to_dict() for item in self.catalog.projection_versions
                ),
                "projection_verifications": tuple(
                    item.to_dict() for item in self.catalog.projection_verifications
                ),
                "projection_activations": tuple(
                    item.to_dict() for item in self.catalog.activations
                ),
                "receipts": tuple(item.to_dict() for item in self.catalog.receipts),
                "fixture_source_links": tuple(
                    {
                        "link_id": (
                            "kitefixturelink_"
                            + _sha256(
                                json.dumps(
                                    {
                                        "fixture_id": self.rehearsal.fixture.fixture_id,
                                        "source_version_id": source_version.version_id,
                                    },
                                    sort_keys=True,
                                    separators=(",", ":"),
                                ).encode("utf-8")
                            )
                        ),
                        "fixture_id": self.rehearsal.fixture.fixture_id,
                        "source_version_id": source_version.version_id,
                    }
                    for source_version in self.catalog.source_versions
                ),
                "fixture_manifests": (
                    {
                        "fixture_id": self.rehearsal.fixture.fixture_id,
                        **self.rehearsal.fixture.manifest.content_identity_dict(),
                    },
                ),
                "policy_reviews": (
                    self.rehearsal.fixture.manifest.policy_record(
                        self.rehearsal.fixture.fixture_id
                    ),
                ),
            },
            evidence_contents=tuple(
                {
                    "envelope_id": envelope_id,
                    "media_type": "text/markdown",
                    "encoding": "utf-8",
                    "content_text": content,
                }
                for envelope_id, content in sorted(self.evidence_contents.items())
            ),
        )
        return release, export

    def _reflect_export_unlocked(
        self,
        release: ContextRelease,
        export: ExportManifest,
    ) -> None:
        unresolved = sum(
            proposal.status in {"pending", "needs_changes"}
            for proposal in self.workbench.proposals.values()
        )
        prior_release = next(iter(self.workbench.releases.values()))
        self.workbench.releases = {
            release.release_id: replace(
                prior_release,
                release_id=release.release_id,
                status="export_ready",
                summary=(
                    "Local accepted context only; unresolved claims are excluded."
                    if unresolved
                    else (
                        "All claims reviewed; the local export contains accepted context "
                        "and excludes rejected claims."
                    )
                ),
                build_id=self.context_build.build_id,
                manifest_id=export.manifest_id,
                validation_status=(
                    "accepted_subset_with_unresolved_claims"
                    if unresolved
                    else "all_claims_reviewed"
                ),
            )
        }

    def create_export(self) -> tuple[ContextRelease, ExportManifest]:
        """Construct an export value in memory without declaring a file written."""

        with self._lock:
            return self._build_export_unlocked()

    @staticmethod
    def _publish_export_atomically(target: Path, payload: bytes) -> None:
        """Publish content-addressed bytes without replacing an existing target."""

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary_path = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary_path, target)
            except FileExistsError:
                if target.read_bytes() != payload:
                    raise ValueError(
                        "an export path already contains different bytes"
                    )
            directory_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def write_export(self) -> Path:
        """Write one deterministic manifest beside the sanitized pilot artifacts."""

        with self._lock:
            release, export = self._build_export_unlocked()
            target = self.artifact_paths[0].parent / f"{export.manifest_id}.json"
            payload = export.to_json().encode("utf-8") + b"\n"
            self._publish_export_atomically(target, payload)
            self._reflect_export_unlocked(release, export)
            resolved = target.resolve()
            self.workbench.last_export_path = str(resolved)
            return resolved


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _normalized_name(value: str) -> str:
    return _TRAILING_AUTHORSHIP.sub("", value.strip()).casefold()


def _name_conflict(document: DocumentRecord) -> bool:
    values: dict[str, str] = {}
    for line in document.content.splitlines():
        if not line.startswith("- ") or ": " not in line:
            continue
        label, value = line[2:].split(": ", 1)
        values[label] = value
    scientific = values.get("Scientific name", "")
    accepted = values.get("Accepted scientific name", "")
    return bool(
        scientific
        and accepted
        and accepted != "not recorded"
        and _normalized_name(scientific) != _normalized_name(accepted)
    )


def _catalog_records(
    fixture: DataboxPilotFixture,
    rehearsal: PilotRehearsal,
    artifact_paths: tuple[Path, ...],
    repository_path: Path,
    recorded_at: str,
) -> CatalogSlice:
    if len(artifact_paths) != 3:
        raise ValueError("catalog preparation requires the three sanitized artifacts")
    derivative_hashes = dict(fixture.manifest.derivative_hashes)
    selected = dict(fixture.manifest.selected_counts)
    input_by_path = {
        item.relative_path: item for item in fixture.manifest.inputs
    }
    input_roles = dict(fixture.manifest.input_roles)

    def source_version_identity(
        *,
        asset_id: str,
        role_prefix: str,
        content_hash: str,
        schema_hash: str,
    ) -> tuple[str, dict[str, object]]:
        role_hashes = {
            role: input_by_path[path].sha256
            for role, path in input_roles.items()
            if role.startswith(role_prefix)
        }
        if not role_hashes:
            raise RuntimeError(f"pilot source has no recorded input roles: {asset_id}")
        identity = {
            "asset_id": asset_id,
            "observed_at": recorded_at,
            "content_hash": content_hash,
            "schema_hash": schema_hash,
            "transform_version": TRANSFORM_VERSION,
            "input_hashes": role_hashes,
        }
        digest = _sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        return digest, identity
    systems = (
        SourceSystem(
            system_id="databox-ebird",
            name="Databox eBird fixture source",
            system_kind="public_api",
            created_at=_PILOT_CATALOG_DEFINITION_AT,
            owner="local-pilot-operator",
            metadata={"fixture_definition": TRANSFORM_VERSION},
        ),
        SourceSystem(
            system_id="databox-gbif",
            name="Databox GBIF fixture source",
            system_kind="public_api",
            created_at=_PILOT_CATALOG_DEFINITION_AT,
            owner="local-pilot-operator",
            metadata={"fixture_definition": TRANSFORM_VERSION},
        ),
    )
    assets = (
        SourceAsset(
            asset_id="databox-ebird-observations",
            system_id=systems[0].system_id,
            name="Bounded eBird observations and taxonomy",
            asset_kind="document_corpus",
            canonical_uri="https://api.ebird.org/v2/data/obs",
            disposition="registered",
            disposition_rationale="Approved only for the provider-free bounded pilot",
            authority_scope="Sanitized recorded public observations in the supplied capture",
            created_at=_PILOT_CATALOG_DEFINITION_AT,
            classification="public_bounded_fixture",
            owner="local-pilot-operator",
            steward="local-pilot-reviewer",
            policy_id="databox-pilot-v1",
        ),
        SourceAsset(
            asset_id="databox-gbif-occurrences",
            system_id=systems[1].system_id,
            name="Bounded GBIF occurrence relation",
            asset_kind="database_relation",
            canonical_uri="https://api.gbif.org/v1/occurrence/search",
            disposition="registered",
            disposition_rationale="Approved only for the provider-free bounded pilot",
            authority_scope="Sanitized occurrence records in the supplied capture",
            created_at=_PILOT_CATALOG_DEFINITION_AT,
            classification="public_bounded_fixture",
            owner="local-pilot-operator",
            steward="local-pilot-reviewer",
            policy_id="databox-pilot-v1",
        ),
    )
    ebird_count = selected["ebird_observations"] + selected["ebird_taxa"]
    gbif_count = selected["gbif_occurrences"]
    ebird_schema_hash = _sha256(
        f"{TRANSFORM_VERSION}:ebird-document-schema".encode("utf-8")
    )
    gbif_schema_hash = _sha256(
        f"{TRANSFORM_VERSION}:gbif-document-relation-schema".encode("utf-8")
    )
    ebird_digest, ebird_identity = source_version_identity(
        asset_id=assets[0].asset_id,
        role_prefix="ebird_",
        content_hash=derivative_hashes["ebird_document"],
        schema_hash=ebird_schema_hash,
    )
    gbif_digest, gbif_identity = source_version_identity(
        asset_id=assets[1].asset_id,
        role_prefix="gbif_",
        content_hash=derivative_hashes["gbif_relation"],
        schema_hash=gbif_schema_hash,
    )
    ebird_version_id = f"databox-ebird-version-{ebird_digest}"
    gbif_version_id = f"databox-gbif-version-{gbif_digest}"
    source_versions = (
        SourceVersion(
            version_id=ebird_version_id,
            asset_id=assets[0].asset_id,
            observed_at=recorded_at,
            content_hash=derivative_hashes["ebird_document"],
            durable_uri=f"kite-source-version://{ebird_version_id}/ebird_document.json",
            coverage=Coverage(
                scope="bounded eBird observation and taxon derivative",
                completeness="sampled",
                observed_at=recorded_at,
                basis="caller-supplied sanitized VCR capture and deterministic allow-list transform",
                included=("scientific names", "species codes", "coarse dates"),
                excluded=("people", "checklist IDs", "private locations", "exact coordinates"),
                limitations=("not an exhaustive provider snapshot",),
                sample_size=ebird_count,
            ),
            reproducibility="immutable",
            acquisition_run_id=f"databox-ebird-acquisition-{ebird_digest}",
            schema_hash=ebird_schema_hash,
            metadata={
                "manifest_uri": f"kite-source-version://{ebird_version_id}/manifest.json",
                "identity_manifest": ebird_identity,
            },
        ),
        SourceVersion(
            version_id=gbif_version_id,
            asset_id=assets[1].asset_id,
            observed_at=recorded_at,
            content_hash=derivative_hashes["gbif_relation"],
            durable_uri=(
                f"kite-source-version://{gbif_version_id}/"
                "gbif_documents.sqlite3#table=gbif_documents"
            ),
            coverage=Coverage(
                scope="bounded GBIF occurrence derivative",
                completeness="sampled",
                observed_at=recorded_at,
                basis="caller-supplied VCR capture and deterministic allow-list transform",
                included=("taxon names", "coarse geography", "record-level license context"),
                excluded=("recorded people", "exact coordinates", "raw occurrence keys"),
                limitations=("not an exhaustive provider snapshot",),
                sample_size=gbif_count,
            ),
            reproducibility="rebuildable",
            acquisition_run_id=f"databox-gbif-acquisition-{gbif_digest}",
            schema_hash=gbif_schema_hash,
            metadata={
                "manifest_uri": f"kite-source-version://{gbif_version_id}/manifest.json",
                "identity_manifest": gbif_identity,
            },
        ),
    )
    raw_receipts = (build_ebird_fixture_apply_payload(fixture),)
    raw_receipt_source = raw_receipts[0].get("source")
    if not isinstance(raw_receipt_source, Mapping):
        raise RuntimeError("the fixture receipt is missing its explicit source contract")
    specs = (
        ProjectionSpec(
            projection_id="pilot-projection-ebird-g1",
            series_id="pilot-projection-ebird",
            asset_id=assets[0].asset_id,
            source_version_id=source_versions[0].version_id,
            connection_id=rehearsal.receipts[0].connection_id,
            region=rehearsal.receipts[0].region,
            namespace=rehearsal.receipts[0].namespace,
            created_at=recorded_at,
            generation=1,
            configuration={
                "fixture_only": True,
                "expected_receipt_artifact_hash": rehearsal.receipts[0].artifact_hash,
                "expected_receipt_source": dict(raw_receipt_source),
                "expected_receipt_source_kind": rehearsal.receipts[0].source_kind,
                "expected_receipt_site_id": rehearsal.receipts[0].site_id,
                "embedding": {
                    "model": rehearsal.receipts[0].embedding.model,
                    "precision": rehearsal.receipts[0].embedding.precision,
                    "dimensions": rehearsal.receipts[0].embedding.dimensions,
                },
                "ranking": rehearsal.receipts[0].ranking.to_dict(),
            },
        ),
    )
    projection_versions: list[ProjectionVersion] = []
    projection_attempts: list[ProjectionAttempt] = []
    projection_verifications: list[ProjectionVerification] = []
    activations: list[ProjectionActivation] = []
    receipts: list[ReceiptRecord] = []
    with SQLiteRepository(repository_path) as repository:
        for system in systems:
            repository.add_source_system(system)
        for asset in assets:
            repository.add_source_asset(asset)
        for version in source_versions:
            repository.add_source_version(version)
        for spec in specs:
            repository.add_projection_spec(spec)
        for index, (spec, source_version, receipt, raw_receipt) in enumerate(
            zip(
                specs,
                source_versions[:1],
                rehearsal.receipts,
                raw_receipts,
                strict=True,
            ),
            1,
        ):
            attempt = ProjectionAttempt(
                attempt_id=f"pilot-attempt-{index}",
                projection_id=spec.projection_id,
                source_version_id=source_version.version_id,
                idempotency_key=f"pilot-job-{index}-{ebird_digest}",
                status="requested",
                started_at=recorded_at,
                metadata={"fixture_only": True},
            )
            repository.start_projection_attempt(attempt)
            repository.transition_projection_attempt(
                attempt.attempt_id,
                "planned",
                at=recorded_at,
                plan_id=receipt.plan_id,
                artifact_hash=receipt.artifact_hash,
            )
            repository.transition_projection_attempt(
                attempt.attempt_id, "applying", at=recorded_at
            )
            receipt_record = ReceiptRecord.from_index_receipt(
                projection_id=spec.projection_id,
                attempt_id=attempt.attempt_id,
                receipt=receipt,
                recorded_at=recorded_at,
                raw_payload=raw_receipt,
            )
            repository.append_receipt(receipt_record)
            receipts.append(receipt_record)
            succeeded_attempt = repository.transition_projection_attempt(
                attempt.attempt_id,
                "succeeded",
                at=recorded_at,
                receipt_id=receipt_record.receipt_id,
            )
            projection_attempts.append(succeeded_attempt)
            projection = ProjectionVersion(
                version_id=f"pilot-projection-version-{index}-{ebird_digest}",
                projection_id=spec.projection_id,
                source_version_id=source_version.version_id,
                attempt_id=attempt.attempt_id,
                receipt_id=receipt_record.receipt_id,
                created_at=recorded_at,
                coverage=source_version.coverage,
                eligibility="eligible",
                verification_status="simulated_fixture",
                eligibility_reason="eligible only inside the provider-free fixture environment",
                retained_stale_rows=0,
                metadata={
                    "fixture_only": True,
                    "production_eligible": False,
                    "verification_level": "simulated_fixture",
                },
            )
            repository.add_projection_version(projection)
            activation = repository.activate_version(
                spec.series_id,
                projection.version_id,
                activation_id=f"pilot-activation-{index}-{ebird_digest}",
                actor_id="local-pilot-reviewer",
                reason="activate only for provider-free context rehearsal",
                activated_at=recorded_at,
                activation_scope="local_evaluation",
            )
            activations.append(activation)
            projection_versions.append(projection)
        if len(repository.source_systems()) != 2 or len(repository.source_assets()) != 2:
            raise RuntimeError("the local source catalog did not preserve both pilot sources")
    return CatalogSlice(
        systems=systems,
        assets=assets,
        source_versions=source_versions,
        projection_specs=specs,
        projection_attempts=tuple(projection_attempts),
        receipts=tuple(receipts),
        projection_versions=tuple(projection_versions),
        projection_verifications=tuple(projection_verifications),
        activations=tuple(activations),
        repository_path=repository_path.resolve(),
    )


def _context_build(
    rehearsal: PilotRehearsal,
    catalog: CatalogSlice,
) -> tuple[
    ContextBuild,
    Mapping[str, EvidenceEnvelope],
    Mapping[str, str],
]:
    adapter = FixtureBuoyAdapter(rehearsal.fixture, rehearsal.receipts)
    receipt_by_namespace = {item.namespace: item for item in rehearsal.receipts}
    source_by_namespace = {
        receipt.namespace: (asset, source_version, projection_version)
        for receipt, asset, source_version, projection_version in zip(
            rehearsal.receipts,
            catalog.assets[:1],
            catalog.source_versions[:1],
            catalog.projection_versions,
            strict=True,
        )
    }
    source_by_namespace[DIRECT_GBIF_NAMESPACE] = (
        catalog.assets[1],
        catalog.source_versions[1],
        None,
    )
    evidence_rows = {
        row_id
        for proposal in rehearsal.proposals
        for row_id in proposal.evidence
    } | {hit.row_id for hit in rehearsal.hits}
    document_by_row: dict[str, tuple[str, DocumentRecord]] = {}
    for namespace in receipt_by_namespace:
        for document in adapter.documents(namespace):
            if document.document_id in evidence_rows:
                if document.document_id in document_by_row:
                    raise RuntimeError("fixture evidence row IDs must be globally unique")
                document_by_row[document.document_id] = (namespace, document)
    for document in rehearsal.fixture.gbif_relation:
        if document.document_id in evidence_rows:
            if document.document_id in document_by_row:
                raise RuntimeError("fixture evidence row IDs must be globally unique")
            document_by_row[document.document_id] = (DIRECT_GBIF_NAMESPACE, document)
    if evidence_rows - set(document_by_row):
        raise RuntimeError("a pilot proposal references unavailable fixture evidence")

    envelopes: list[EvidenceEnvelope] = []
    by_row: dict[str, EvidenceEnvelope] = {}
    evidence_contents: dict[str, str] = {}
    for row_id in sorted(document_by_row):
        namespace, document = document_by_row[row_id]
        receipt = receipt_by_namespace.get(namespace)
        asset, source_version, projection_version = source_by_namespace[namespace]
        content_hash = _sha256(document.content.encode("utf-8"))
        envelope = EvidenceEnvelope(
            source_asset_id=asset.asset_id,
            source_version_id=source_version.version_id,
            projection_version_id=(
                None if projection_version is None else projection_version.version_id
            ),
            connection_id=None if receipt is None else receipt.connection_id,
            region=None if receipt is None else receipt.region,
            namespace=None if receipt is None else namespace,
            row_id=row_id,
            apply_id=None if receipt is None else receipt.apply_id,
            artifact_hash=None if receipt is None else receipt.artifact_hash,
            content_hash=content_hash,
            source_uri=(
                f"{source_version.durable_uri}&row_id={row_id}"
                if receipt is None
                else document.source_uri
            ),
            content_uri=f"kite-content://sha256/{content_hash}",
            media_type="text/markdown",
            canonicalization_version=TRANSFORM_VERSION,
            policy_version_id="databox-pilot-v1",
        )
        envelopes.append(envelope)
        by_row[row_id] = envelope
        evidence_contents[envelope.envelope_id] = document.content

    hit_rank = {
        hit.row_id: index for index, hit in enumerate(rehearsal.hits, 1)
    }
    selections = tuple(
        EvidenceSelection(
            envelope_id=envelope.envelope_id,
            retrieval_run_id=f"fixture-retrieval-{rehearsal.fixture.fixture_id[-12:]}",
            query_id="databox-bird-species-context",
            local_rank=hit_rank.get(envelope.row_id, len(hit_rank) + index),
            fused_rank=hit_rank.get(envelope.row_id),
            rationale=(
                "selected by deterministic cross-namespace retrieval"
                if envelope.row_id in hit_rank
                else "included explicitly for bounded proposal evidence coverage"
            ),
        )
        for index, envelope in enumerate(envelopes, 1)
    )
    build = ContextBuild.create(
        purpose="Review cross-source Species context from bounded Databox fixtures",
        envelopes=envelopes,
        selections=selections,
    )
    return build, by_row, evidence_contents


def _proposal_revision(
    proposal: PilotProposal,
    *,
    build: ContextBuild,
    evidence_by_row: Mapping[str, EvidenceEnvelope],
    documents_by_row: Mapping[str, DocumentRecord],
    dependency_proposals: Mapping[str, ProposalRevision],
    generator: GeneratorIdentity,
) -> ProposalRevision:
    for mapping in proposal.claim.get("source_mappings", ()):  # type: ignore[union-attr]
        if not isinstance(mapping, Mapping) or mapping.get("path") not in _PILOT_MAPPING_PATHS:
            raise RuntimeError("a pilot proposal contains an unresolvable source mapping")
    supporting = [evidence_by_row[row_id].envelope_id for row_id in proposal.evidence]
    contradicting: list[str] = []
    if proposal.kind in {"business_key", "taxonomy"}:
        for row_id in tuple(proposal.evidence):
            document = documents_by_row[row_id]
            if _name_conflict(document):
                envelope_id = evidence_by_row[row_id].envelope_id
                supporting.remove(envelope_id)
                contradicting.append(envelope_id)
    if not supporting:
        raise RuntimeError("a pilot proposal must retain supporting evidence")
    expected = tuple(
        dependency_proposals[dependency].proposal_revision_id
        for dependency in proposal.dependencies
    )
    return ProposalRevision.create(
        proposal_id=proposal.proposal_id,
        revision_number=1,
        kind=proposal.kind,  # type: ignore[arg-type]
        payload={
            "title": proposal.title,
            "summary": proposal.summary,
            "fixture_only": True,
            "claim_schema_version": 1,
            "claim": dict(proposal.claim),
        },
        context_build_id=build.build_id,
        supporting_evidence=supporting,
        contradicting_evidence=contradicting,
        generator=generator,
        assumptions=(
            "Authorship suffix removal is a proposal-time normalization, not synonym proof.",
            "The bounded captures do not establish temporal key stability.",
        ),
        confidence=ConfidenceAssessment(
            score=min(proposal.confidence, 0.6) if contradicting else proposal.confidence,
            rationale=(
                "A source accepted-name conflict is retained as contradicting evidence; steward review is required."
                if contradicting
                else "Deterministic bounded fixture proposal; steward review remains authoritative."
            ),
            components=(
                ConfidenceComponent(
                    name="bounded_cross_source_support",
                    score=proposal.confidence,
                    rationale="Score is derived from deterministic fixture support, not a model judgment.",
                ),
            ),
        ),
        validation_requirements=proposal.validation_requirements,
        dependencies=proposal.dependencies,
        expected_dependency_revisions=expected,
    )


def _relevant_excerpt(proposal: ProposalRevision, content: str) -> str:
    """Choose a readable passage that is relevant to the exact reviewed claim."""

    claim = proposal.payload.get("claim")
    if not isinstance(claim, Mapping):
        return " ".join(content.split())[:500]
    terms: list[str] = []
    for key in ("source_value", "target_value"):
        term = claim.get(key)
        if isinstance(term, str) and term.strip():
            terms.append(term.strip())
    title = str(proposal.payload.get("title", ""))
    if proposal.kind == "business_key" or "Species" in title:
        terms.append("Scientific name")
    if "eBird Observation" in title:
        terms.append("Recorded observations")
    if "GBIF Occurrence" in title or "Occurrence" in title:
        terms.append("GBIF occurrence")
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    for term in terms:
        for index, line in enumerate(lines):
            if term.casefold() in line.casefold():
                start = max(0, index - 1)
                return " ".join(lines[start : index + 5])[:500]
    return " ".join(lines)[:500]


def _domain_workbench(
    catalog: CatalogSlice,
    build: ContextBuild,
    proposals: tuple[ProposalRevision, ...],
    evidence_contents: Mapping[str, str],
    local_bindings: Mapping[str, str],
) -> WorkbenchState:
    projection_by_asset = {
        projection.asset_id: projection for projection in catalog.projection_specs
    }
    sources_list: list[WorkbenchSource] = []
    for asset, source_version in zip(
        catalog.assets, catalog.source_versions, strict=True
    ):
        projection = projection_by_asset.get(asset.asset_id)
        sources_list.append(
            WorkbenchSource(
                source_id=asset.asset_id,
                title=asset.name,
                kind=asset.asset_kind,
                version_id=source_version.version_id,
                summary=(
                    f"{asset.authority_scope}. Coverage is {source_version.coverage.completeness}; "
                    f"disposition is {asset.disposition}."
                ),
                durable_locator=source_version.durable_uri,
                local_binding=local_bindings.get(asset.asset_id, ""),
                projection_target=(
                    ""
                    if projection is None
                    else " / ".join(
                        (projection.connection_id, projection.region, projection.namespace)
                    )
                ),
                provenance=(
                    source_version.content_hash,
                    source_version.acquisition_run_id,
                    source_version.durable_uri,
                ),
                coverage=source_version.coverage.completeness,
                projection_health=(
                    "not_projected_direct_sql"
                    if projection is None
                    else "simulated_fixture_only"
                ),
            )
        )
    sources = tuple(sources_list)
    envelope_by_id = {item.envelope_id: item for item in build.envelopes}
    review_items: list[ReviewProposal] = []
    for proposal in proposals:
        referenced = tuple(
            dict.fromkeys(
                (*proposal.supporting_evidence, *proposal.contradicting_evidence)
            )
        )
        evidence_details = tuple(
            WorkbenchEvidence(
                envelope_id=envelope_id,
                source_asset_id=envelope_by_id[envelope_id].source_asset_id,
                source_version_id=envelope_by_id[envelope_id].source_version_id,
                retrieval_mode=(
                    "direct_sql"
                    if envelope_by_id[envelope_id].projection_version_id is None
                    else "buoy_projection"
                ),
                excerpt=_relevant_excerpt(proposal, evidence_contents[envelope_id]),
                content_hash=envelope_by_id[envelope_id].content_hash,
            )
            for envelope_id in referenced
        )
        review_items.append(
            ReviewProposal(
                proposal_id=proposal.proposal_id,
                title=str(proposal.payload["title"]),
                summary=str(proposal.payload["summary"]),
                kind=proposal.kind,
                confidence=proposal.confidence.score,
                evidence=proposal.supporting_evidence,
                contradicting_evidence=proposal.contradicting_evidence,
                dependencies=proposal.dependencies,
                validation_requirements=proposal.validation_requirements,
                assumptions=proposal.assumptions,
                claim=dict(proposal.payload["claim"]),
                evidence_details=evidence_details,
                expected_dependency_revisions=proposal.expected_dependency_revisions,
                proposal_revision_id=proposal.proposal_revision_id,
                generator_label=(
                    f"{proposal.generator.kind} · {proposal.generator.name} "
                    f"{proposal.generator.version}"
                ),
                confidence_rationale=proposal.confidence.rationale,
            )
        )
    review = tuple(review_items)
    workbench_build = WorkbenchContextBuild(
        build_id=build.build_id,
        title="Databox birds cross-source context build",
        source_ids=tuple(item.source_id for item in sources),
        status="ready_for_review",
        summary=build.purpose,
        snapshot_id=build.build_id,
        proposal_count=len(proposals),
        evidence=build.envelope_ids,
    )
    placeholder_release = WorkbenchRelease(
        release_id=f"pending-{build.build_id}",
        title="Databox birds governed-context export",
        status="blocked_on_review",
        summary="Only accepted claims can enter a local export; no publisher is enabled.",
        build_id=build.build_id,
        validation_status="blocked_on_review",
    )
    state = WorkbenchState.create(
        sources=sources,
        builds=(workbench_build,),
        proposals=review,
        releases=(placeholder_release,),
    )
    state.export_enabled = True
    return state


def prepare_governed_databox_vertical_slice(
    fixture: DataboxPilotFixture,
    *,
    artifact_directory: Path,
) -> GovernedReviewSession:
    """Prepare the bounded slice with every proposal still awaiting review.

    This is the application entry point: it persists the source catalog and
    sanitized derivatives locally, registers immutable proposals, and exposes
    a workbench session. It makes no provider or publisher reachable.
    """

    fixture.require_policy_approval()
    materialized_paths = materialize_fixture(fixture, artifact_directory)
    gbif_materialization = materialize_gbif_sqlite(
        fixture,
        materialized_paths[0].parent / "gbif_documents.sqlite3",
    )
    rehearsal = run_provider_free_rehearsal(
        fixture,
        gbif_relation_path=gbif_materialization.database_path,
    )
    repository_path = materialized_paths[0].parent / "kite_catalog.sqlite3"
    catalog = _catalog_records(
        fixture,
        rehearsal,
        materialized_paths,
        repository_path,
        fixture.manifest.source_observed_at,
    )
    artifact_paths = (
        *materialized_paths,
        gbif_materialization.database_path,
        catalog.repository_path,
    )
    build, evidence_by_row, evidence_contents = _context_build(rehearsal, catalog)
    adapter = FixtureBuoyAdapter(fixture, rehearsal.receipts)
    documents_by_row = {
        document.document_id: document
        for receipt in rehearsal.receipts
        for document in adapter.documents(receipt.namespace)
    }
    documents_by_row.update(
        {document.document_id: document for document in fixture.gbif_relation}
    )
    generator = GeneratorIdentity(
        kind="rule",
        name="databox-birds-bounded-proposer",
        version="1",
        run_id=f"pilot-{fixture.fixture_id[-16:]}",
        configuration_hash=_sha256(
            json.dumps(
                fixture.manifest.to_dict(),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ),
    )
    repository = InMemoryContextRepository()
    repository.save_build(build)
    kind_order = {
        "concept": 0,
        "relationship": 1,
        "taxonomy": 2,
        "business_key": 3,
        "dv_mapping": 4,
    }
    ordered = tuple(
        sorted(
            rehearsal.proposals,
            key=lambda item: (kind_order.get(item.kind, 5), item.proposal_id),
        )
    )
    revisions: list[ProposalRevision] = []
    revision_by_proposal: dict[str, ProposalRevision] = {}
    for item in ordered:
        revision = _proposal_revision(
            item,
            build=build,
            evidence_by_row=evidence_by_row,
            documents_by_row=documents_by_row,
            dependency_proposals=revision_by_proposal,
            generator=generator,
        )
        repository.register_proposal(revision)
        revisions.append(revision)
        revision_by_proposal[revision.proposal_id] = revision
    proposal_revisions = tuple(revisions)
    workbench = _domain_workbench(
        catalog,
        build,
        proposal_revisions,
        evidence_contents,
        {
            catalog.assets[0].asset_id: materialized_paths[1].resolve().as_uri(),
            catalog.assets[1].asset_id: (
                f"{gbif_materialization.database_path.resolve().as_uri()}"
                "#table=gbif_documents"
            ),
        },
    )
    rehearsal = replace(rehearsal, workbench=workbench)
    return GovernedReviewSession(
        rehearsal=rehearsal,
        catalog=catalog,
        context_build=build,
        proposals=proposal_revisions,
        repository=repository,
        workbench=workbench,
        artifact_paths=artifact_paths,
        evidence_contents=evidence_contents,
    )


def run_governed_databox_vertical_slice(
    fixture: DataboxPilotFixture,
    *,
    artifact_directory: Path,
    reviewer_id: str = "scripted-local-example",
) -> GovernedPilotResult:
    """Run a deterministic mixed-decision example over the prepared slice.

    This helper proves the lifecycle in tests. Interactive use should call
    :func:`prepare_governed_databox_vertical_slice` and record actual operator
    decisions through :class:`GovernedReviewSession`.
    """

    session = prepare_governed_databox_vertical_slice(
        fixture,
        artifact_directory=artifact_directory,
    )
    for proposal in session.proposals:
        needs_structural_validation = proposal.kind in {"business_key", "dv_mapping"}
        session.decide(
            proposal.proposal_id,
            "needs_changes" if needs_structural_validation else "accept",
            (
                "Structural and temporal validation is required before this implementation claim can be governed."
                if needs_structural_validation
                else "Accept the bounded semantic claim for the scripted local example."
            ),
            reviewer_id=reviewer_id,
        )

    governed = session.governed_revisions()
    release, export = session.create_export()
    return GovernedPilotResult(
        rehearsal=session.rehearsal,
        catalog=session.catalog,
        context_build=session.context_build,
        proposals=session.proposals,
        decisions=session.repository.decision_history(),
        governed_revisions=governed,
        release=release,
        export=export,
        workbench=session.workbench,
        artifact_paths=session.artifact_paths,
        evidence_contents=session.evidence_contents,
    )
