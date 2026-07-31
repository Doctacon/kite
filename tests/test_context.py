from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
import json
import unittest

from kite_context.context import (
    ConfidenceAssessment,
    ConfidenceComponent,
    ContextBuild,
    EvidenceEnvelope,
    EvidenceSelection,
    GeneratorIdentity,
    InMemoryContextRepository,
    ProposalKind,
    ProposalRevision,
)
from kite_context.models import ContractError


def make_envelope(
    number: int,
    *,
    source_asset_id: str,
    source_version_id: str,
    projection_version_id: str,
    namespace: str,
) -> EvidenceEnvelope:
    return EvidenceEnvelope(
        source_asset_id=source_asset_id,
        source_version_id=source_version_id,
        projection_version_id=projection_version_id,
        connection_id="pilot-turbopuffer",
        region="gcp-us-central1",
        namespace=namespace,
        row_id=f"row-{number}",
        apply_id=f"apply-{number}",
        artifact_hash=f"{number + 100:064x}",
        content_hash=f"{number:064x}",
        source_uri=f"source://{source_asset_id}/{source_version_id}",
        content_uri=f"artifact://pilot/{number}",
        media_type="application/json",
        policy_version_id="policy-public-v1",
    )


def make_build() -> tuple[ContextBuild, EvidenceEnvelope, EvidenceEnvelope]:
    ebird = make_envelope(
        1,
        source_asset_id="ebird-observations",
        source_version_id="ebird-fixture-v1",
        projection_version_id="projection-ebird-v1",
        namespace="pilot-ebird-v1",
    )
    gbif = make_envelope(
        2,
        source_asset_id="gbif-occurrences",
        source_version_id="gbif-fixture-v1",
        projection_version_id="projection-gbif-v1",
        namespace="pilot-gbif-v1",
    )
    selections = (
        EvidenceSelection(
            envelope_id=ebird.envelope_id,
            retrieval_run_id="retrieval-1",
            query_id="species-identity",
            local_rank=1,
            fused_rank=2,
            rationale="eBird scientific-name evidence",
        ),
        EvidenceSelection(
            envelope_id=gbif.envelope_id,
            retrieval_run_id="retrieval-1",
            query_id="species-identity",
            local_rank=2,
            fused_rank=1,
            rationale="GBIF accepted-name and taxon evidence",
        ),
    )
    return (
        ContextBuild.create(
            purpose="Propose cross-source bird-species context",
            envelopes=(ebird, gbif),
            selections=selections,
        ),
        ebird,
        gbif,
    )


def generator() -> GeneratorIdentity:
    return GeneratorIdentity(
        kind="rule",
        name="normalized-name-candidate",
        version="1",
        run_id="pilot-run-1",
        configuration_hash="a" * 64,
    )


def confidence() -> ConfidenceAssessment:
    return ConfidenceAssessment(
        score=0.82,
        rationale="Exact normalized labels agree, but key stability remains unproven.",
        components=(
            ConfidenceComponent(
                name="cross_source_support",
                score=0.9,
                rationale="Both source versions contain the candidate name.",
            ),
            ConfidenceComponent(
                name="key_stability",
                score=0.55,
                rationale="Only one bounded source version was observed.",
            ),
        ),
    )


def proposal(
    build: ContextBuild,
    ebird: EvidenceEnvelope,
    *,
    proposal_id: str,
    revision_number: int = 1,
    kind: ProposalKind = "concept",
    label: str = "Bird species",
    dependencies: tuple[str, ...] = (),
    expected_dependency_revisions: tuple[str, ...] = (),
    contradicting_evidence: tuple[str, ...] = (),
) -> ProposalRevision:
    requirements: tuple[str, ...] = ()
    if kind in {"business_key", "dv_mapping"}:
        requirements = (
            "Profile key nullability and stability across at least two source versions",
        )
    source_mappings = [
        {
            "source_asset_id": ebird.source_asset_id,
            "path": "scientific_name",
            "role": "test evidence field",
        }
    ]
    claims: dict[str, dict[str, object]] = {
        "concept": {
            "claim_type": "concept",
            "concept_id": proposal_id,
            "name": label,
            "definition": f"Test concept for {label}",
            "source_mappings": source_mappings,
        },
        "alias": {
            "claim_type": "alias",
            "alias_id": proposal_id,
            "concept_id": "species",
            "alias": label,
            "scope": "test fixture",
            "source_mappings": source_mappings,
        },
        "relationship": {
            "claim_type": "relationship",
            "relationship_id": proposal_id,
            "name": label,
            "source_concept_id": "observation",
            "target_concept_id": "species",
            "cardinality": "many-to-one candidate",
            "source_mappings": source_mappings,
        },
        "taxonomy": {
            "claim_type": "taxonomy",
            "alignment_id": proposal_id,
            "subject_concept_id": "species",
            "source_value": label,
            "target_value": label,
            "match_rule": "exact test equality",
            "source_mappings": source_mappings,
        },
        "business_key": {
            "claim_type": "business_key",
            "key_id": proposal_id,
            "concept_id": "species",
            "expression": "normalized_name",
            "normalization": "casefold(trim(name))",
            "scope": "test fixture",
            "source_mappings": source_mappings,
        },
        "dv_mapping": {
            "claim_type": "dv_mapping",
            "mapping_id": proposal_id,
            "source_mappings": source_mappings,
            "components": [
                {
                    "component_id": "hub-species",
                    "component_type": "hub",
                    "name": "HUB_SPECIES",
                    "business_key_proposal_id": "species-business-key",
                }
            ],
        },
    }
    return ProposalRevision.create(
        proposal_id=proposal_id,
        revision_number=revision_number,
        kind=kind,
        payload={
            "title": label,
            "summary": f"Structured {kind} test proposal",
            "claim_schema_version": 1,
            "claim": claims[kind],
        },
        context_build_id=build.build_id,
        supporting_evidence=(ebird.envelope_id,),
        contradicting_evidence=contradicting_evidence,
        generator=generator(),
        assumptions=("Scientific-name normalization is source scoped",),
        confidence=confidence(),
        validation_requirements=requirements,
        dependencies=dependencies,
        expected_dependency_revisions=expected_dependency_revisions,
    )


class ContextContractTests(unittest.TestCase):
    def test_repository_rejects_forged_content_addressed_ids(self) -> None:
        build, ebird, _ = make_build()
        repository = InMemoryContextRepository()
        with self.assertRaisesRegex(ContractError, "build identity"):
            repository.save_build(replace(build, build_id="kitebuild_forged"))

        repository.save_build(build)
        candidate = proposal(build, ebird, proposal_id="species")
        with self.assertRaisesRegex(ContractError, "proposal revision identity"):
            repository.register_proposal(
                replace(candidate, proposal_revision_id="kiteprop_forged")
            )

    def test_direct_source_evidence_does_not_require_a_search_projection(self) -> None:
        direct = EvidenceEnvelope(
            source_asset_id="warehouse-orders",
            source_version_id="warehouse-orders-snapshot-1",
            projection_version_id=None,
            connection_id=None,
            region=None,
            namespace=None,
            row_id="order-1",
            apply_id=None,
            artifact_hash=None,
            content_hash="f" * 64,
            source_uri="warehouse://analytics/orders",
            content_uri="object://snapshots/orders/1.json",
            media_type="application/json",
        )
        selection = EvidenceSelection(
            envelope_id=direct.envelope_id,
            retrieval_run_id="sql-profile-1",
            query_id="orders-key-profile",
            local_rank=1,
            rationale="selected by an explicit warehouse query",
        )

        build = ContextBuild.create(
            purpose="Review direct warehouse evidence",
            envelopes=(direct,),
            selections=(selection,),
        )

        self.assertEqual(build.projection_version_ids, ())
        self.assertIsNone(direct.to_manifest()["namespace"])
        with self.assertRaisesRegex(ContractError, "credentials"):
            replace(
                direct,
                content_uri=(
                    "https://user:password@example.com/content?accessToken=secret"
                ),
            )
        with self.assertRaisesRegex(ContractError, "projection evidence requires"):
            EvidenceEnvelope(
                source_asset_id="warehouse-orders",
                source_version_id="warehouse-orders-snapshot-1",
                projection_version_id="projection-1",
                connection_id=None,
                region=None,
                namespace=None,
                row_id="order-1",
                apply_id=None,
                artifact_hash=None,
                content_hash="f" * 64,
                source_uri="warehouse://analytics/orders",
                content_uri="object://snapshots/orders/1.json",
                media_type="application/json",
            )

    def test_context_build_is_order_independent_and_keeps_selection_separate(self) -> None:
        build, ebird, gbif = make_build()
        reverse = ContextBuild.create(
            purpose=build.purpose,
            envelopes=reversed(build.envelopes),
            selections=reversed(build.selections),
        )

        self.assertEqual(build.build_id, reverse.build_id)
        self.assertEqual(build.source_version_ids, ("ebird-fixture-v1", "gbif-fixture-v1"))
        self.assertNotIn("local_rank", ebird.to_manifest())
        self.assertEqual(build.selections[0].envelope_id in build.envelope_ids, True)
        self.assertNotEqual(ebird.envelope_id, gbif.envelope_id)
        with self.assertRaises(FrozenInstanceError):
            ebird.row_id = "changed"  # type: ignore[misc]

        unknown = EvidenceSelection(
            envelope_id="kiteev_unknown",
            retrieval_run_id="retrieval-2",
            query_id="species-identity",
            local_rank=1,
        )
        with self.assertRaisesRegex(ContractError, "reference envelopes"):
            ContextBuild.create(
                purpose="invalid build", envelopes=(ebird,), selections=(unknown,)
            )

    def test_all_proposal_kinds_preserve_governance_inputs(self) -> None:
        build, ebird, gbif = make_build()
        repository = InMemoryContextRepository()
        repository.save_build(build)

        kinds: tuple[ProposalKind, ...] = (
            "concept",
            "alias",
            "relationship",
            "taxonomy",
            "business_key",
            "dv_mapping",
        )
        for kind in kinds:
            with self.subTest(kind=kind):
                candidate = proposal(
                    build,
                    ebird,
                    proposal_id=f"candidate-{kind}",
                    kind=kind,
                    contradicting_evidence=(gbif.envelope_id,),
                )
                repository.register_proposal(candidate)
                manifest = candidate.to_manifest()
                self.assertEqual(manifest["kind"], kind)
                self.assertEqual(manifest["generator"]["run_id"], "pilot-run-1")
                self.assertEqual(manifest["confidence"]["score"], 0.82)
                self.assertEqual(manifest["contradicting_evidence"], [gbif.envelope_id])
                self.assertTrue(manifest["assumptions"])
                if kind in {"business_key", "dv_mapping"}:
                    self.assertTrue(manifest["validation_requirements"])

                mutable_copy = candidate.payload
                mutable_copy["title"] = "changed"
                self.assertNotEqual(candidate.payload["title"], "changed")

        structured_key = proposal(
            build,
            ebird,
            proposal_id="invalid-hub-key",
            kind="business_key",
        )
        with self.assertRaisesRegex(ContractError, "require validation"):
            ProposalRevision.create(
                proposal_id="invalid-hub-key",
                revision_number=1,
                kind="business_key",
                payload=structured_key.payload,
                context_build_id=build.build_id,
                supporting_evidence=(ebird.envelope_id,),
                generator=generator(),
                confidence=confidence(),
            )

    def test_proposal_registration_rejects_evidence_outside_the_build(self) -> None:
        build, ebird, _ = make_build()
        repository = InMemoryContextRepository()
        repository.save_build(build)
        unrelated = make_envelope(
            3,
            source_asset_id="other",
            source_version_id="other-v1",
            projection_version_id="projection-other-v1",
            namespace="other-v1",
        )
        candidate = proposal(
            build,
            unrelated,
            proposal_id="unsupported-concept",
            label="Unsupported",
        )

        with self.assertRaisesRegex(ContractError, "belong to its context build"):
            repository.register_proposal(candidate)
        self.assertEqual(repository.proposal_history(candidate.proposal_id), ())
        self.assertIn(ebird.envelope_id, build.envelope_ids)

    def test_review_outcomes_are_immutable_and_rejection_history_is_retained(self) -> None:
        build, ebird, _ = make_build()
        repository = InMemoryContextRepository()
        repository.save_build(build)

        first = proposal(build, ebird, proposal_id="species")
        repository.register_proposal(first)
        rejected = repository.decide(
            first.proposal_revision_id,
            outcome="reject",
            reviewer_id="steward-1",
            rationale="The candidate conflates species and subspecies.",
        )
        self.assertIsNone(repository.current_governed("species"))
        self.assertIs(
            rejected,
            repository.decide(
                first.proposal_revision_id,
                outcome="reject",
                reviewer_id="steward-1",
                rationale="The candidate conflates species and subspecies.",
            ),
        )
        with self.assertRaisesRegex(ContractError, "immutable review decision"):
            repository.decide(
                first.proposal_revision_id,
                outcome="accept",
                reviewer_id="steward-1",
                rationale="Changed my mind",
            )

        second = proposal(
            build,
            ebird,
            proposal_id="species",
            revision_number=2,
            label="Bird taxon",
        )
        repository.register_proposal(second)
        repository.decide(
            second.proposal_revision_id,
            outcome="request_changes",
            reviewer_id="steward-1",
            rationale="Add explicit hybrid handling.",
        )
        third = proposal(
            build,
            ebird,
            proposal_id="species",
            revision_number=3,
            label="Bird taxon with source-scoped hybrids",
        )
        repository.register_proposal(third)
        repository.decide(
            third.proposal_revision_id,
            outcome="accept",
            reviewer_id="steward-1",
            rationale="The revised identity boundary is sufficiently explicit.",
        )

        self.assertEqual(
            [item.outcome for item in repository.decision_history("species")],
            ["reject", "request_changes", "accept"],
        )
        self.assertEqual(len(repository.proposal_history("species")), 3)
        governed = repository.current_governed("species")
        assert governed is not None
        self.assertEqual(governed.revision_number, 3)

    def test_acceptance_supersedes_without_mutating_prior_governed_revision(self) -> None:
        build, ebird, _ = make_build()
        repository = InMemoryContextRepository()
        repository.save_build(build)

        first = proposal(build, ebird, proposal_id="species")
        repository.register_proposal(first)
        repository.decide(
            first.proposal_revision_id,
            outcome="accept",
            reviewer_id="steward-1",
            rationale="Accept initial bounded definition.",
        )
        governed_first = repository.current_governed("species")
        assert governed_first is not None

        wrong_kind = proposal(
            build,
            ebird,
            proposal_id="species",
            revision_number=2,
            kind="alias",
            label="A type change must not supersede a concept",
        )
        with self.assertRaisesRegex(ContractError, "proposal kind cannot change"):
            repository.register_proposal(wrong_kind)

        second = proposal(
            build,
            ebird,
            proposal_id="species",
            revision_number=2,
            label="Bird species excluding hybrids",
        )
        repository.register_proposal(second)
        repository.decide(
            second.proposal_revision_id,
            outcome="accept",
            reviewer_id="steward-1",
            rationale="Accept the clarified scope.",
        )
        governed_second = repository.current_governed("species")
        assert governed_second is not None

        self.assertEqual(governed_second.supersedes, governed_first.governed_revision_id)
        self.assertEqual(governed_first.supersedes, None)
        self.assertEqual(
            repository.governed_history("species"),
            (governed_first, governed_second),
        )

    def test_failed_acceptance_commits_neither_decision_nor_governed_revision(self) -> None:
        build, ebird, _ = make_build()
        repository = InMemoryContextRepository()
        repository.save_build(build)

        species_v1 = proposal(build, ebird, proposal_id="species")
        repository.register_proposal(species_v1)
        repository.decide(
            species_v1.proposal_revision_id,
            outcome="accept",
            reviewer_id="steward-1",
            rationale="Accept initial species definition.",
        )
        governed_v1 = repository.current_governed("species")
        assert governed_v1 is not None

        relationship = proposal(
            build,
            ebird,
            proposal_id="species-observation-link",
            kind="relationship",
            dependencies=("species",),
            expected_dependency_revisions=(species_v1.proposal_revision_id,),
        )
        repository.register_proposal(relationship)

        species_v2 = proposal(
            build,
            ebird,
            proposal_id="species",
            revision_number=2,
            label="Revised species boundary",
        )
        repository.register_proposal(species_v2)
        repository.decide(
            species_v2.proposal_revision_id,
            outcome="accept",
            reviewer_id="steward-1",
            rationale="Supersede the initial species definition.",
        )

        with self.assertRaisesRegex(ContractError, "reviewed dependency revisions"):
            repository.decide(
                relationship.proposal_revision_id,
                outcome="accept",
                reviewer_id="steward-1",
                rationale="Attempt to accept a stale dependency.",
            )
        self.assertEqual(repository.decision_history("species-observation-link"), ())
        self.assertIsNone(repository.current_governed("species-observation-link"))

    def test_dependent_proposal_can_be_reviewed_before_its_dependency_is_accepted(self) -> None:
        build, ebird, _ = make_build()
        repository = InMemoryContextRepository()
        repository.save_build(build)

        key = proposal(
            build,
            ebird,
            proposal_id="species-business-key",
            kind="business_key",
        )
        repository.register_proposal(key)
        unpinned_hub = proposal(
            build,
            ebird,
            proposal_id="unpinned-species-hub",
            kind="dv_mapping",
            dependencies=("species-business-key",),
        )
        with self.assertRaisesRegex(ContractError, "must pin one exact proposal revision"):
            repository.register_proposal(unpinned_hub)
        hub = proposal(
            build,
            ebird,
            proposal_id="species-hub",
            kind="dv_mapping",
            dependencies=("species-business-key",),
            expected_dependency_revisions=(key.proposal_revision_id,),
        )
        repository.register_proposal(hub)

        with self.assertRaisesRegex(ContractError, "dependency to be accepted"):
            repository.decide(
                hub.proposal_revision_id,
                outcome="accept",
                reviewer_id="steward-1",
                rationale="Attempt acceptance before its key is governed.",
            )
        self.assertEqual(repository.decision_history("species-hub"), ())
        repository.decide(
            hub.proposal_revision_id,
            outcome="request_changes",
            reviewer_id="steward-1",
            rationale="The Hub remains blocked until its business key is accepted.",
        )
        self.assertEqual(
            repository.decision_history("species-hub")[0].outcome,
            "request_changes",
        )
        self.assertIsNone(repository.current_governed("species-hub"))

    def test_release_is_dependency_closed_and_export_requires_catalog_closure(self) -> None:
        build, ebird, _ = make_build()
        repository = InMemoryContextRepository()
        repository.save_build(build)

        governed: dict[str, object] = {}
        for proposal_id in ("species", "observation"):
            candidate = proposal(build, ebird, proposal_id=proposal_id)
            repository.register_proposal(candidate)
            repository.decide(
                candidate.proposal_revision_id,
                outcome="accept",
                reviewer_id="steward-1",
                rationale=f"Accept {proposal_id} definition.",
            )
            governed[proposal_id] = repository.current_governed(proposal_id)
        species = governed["species"]
        observation = governed["observation"]
        assert species is not None and observation is not None

        link = proposal(
            build,
            ebird,
            proposal_id="species-observation-link",
            kind="relationship",
            dependencies=("species", "observation"),
            expected_dependency_revisions=(
                species.proposal_revision_id,  # type: ignore[union-attr]
                observation.proposal_revision_id,  # type: ignore[union-attr]
            ),
        )
        repository.register_proposal(link)
        repository.decide(
            link.proposal_revision_id,
            outcome="accept",
            reviewer_id="steward-1",
            rationale="The link is supported by both governed concepts.",
        )
        governed_link = repository.current_governed("species-observation-link")
        assert governed_link is not None

        with self.assertRaisesRegex(ContractError, "missing governed dependencies"):
            repository.create_release(
                release_name="pilot-v1",
                governed_revision_ids=(governed_link.governed_revision_id,),
            )

        revision_ids = (
            governed_link.governed_revision_id,
            species.governed_revision_id,  # type: ignore[union-attr]
            observation.governed_revision_id,  # type: ignore[union-attr]
        )
        release = repository.create_release(
            release_name="pilot-v1", governed_revision_ids=revision_ids
        )
        same_release = repository.create_release(
            release_name="pilot-v1", governed_revision_ids=reversed(revision_ids)
        )
        self.assertEqual(release.release_id, same_release.release_id)
        self.assertEqual(
            release.governed_revisions[-1].governed_revision_id,
            governed_link.governed_revision_id,
        )

        with self.assertRaisesRegex(ContractError, "complete catalog provenance"):
            repository.export_release(release.release_id)
        self.assertFalse(hasattr(repository, "publish"))

        species_v2 = proposal(
            build,
            ebird,
            proposal_id="species",
            revision_number=2,
            label="Species revision requiring dependent reconsideration",
        )
        repository.register_proposal(species_v2)
        repository.decide(
            species_v2.proposal_revision_id,
            outcome="accept",
            reviewer_id="steward-1",
            rationale="Supersede species while retaining the prior release.",
        )
        governed_species_v2 = repository.current_governed("species")
        assert governed_species_v2 is not None
        with self.assertRaisesRegex(ContractError, "missing governed dependencies"):
            repository.create_release(
                release_name="pilot-v2",
                governed_revision_ids=(
                    governed_species_v2.governed_revision_id,
                    observation.governed_revision_id,  # type: ignore[union-attr]
                    governed_link.governed_revision_id,
                ),
            )
        self.assertEqual(repository.release(release.release_id), release)


if __name__ == "__main__":
    unittest.main()
