from __future__ import annotations

from dataclasses import replace
from io import BytesIO
import unittest
from urllib.parse import urlencode

from kite_context.workbench import (
    ContextBuild,
    ReviewProposal,
    WorkbenchApp,
    WorkbenchRelease,
    WorkbenchSource,
    WorkbenchState,
    render_path,
)


def sample_state() -> WorkbenchState:
    sources = (
        WorkbenchSource(
            source_id="ebird/source",
            title="eBird <observations>",
            kind="document",
            version_id="source-version-1",
            summary="Sanitized & bounded",
            durable_locator="fixture://local/ebird-v1",
            projection_target="fixture / local / ebird-v1",
            provenance=("a" * 64,),
        ),
        WorkbenchSource(
            source_id="gbif",
            title="GBIF occurrences",
            kind="relation",
            version_id="source-version-2",
        ),
    )
    proposals = (
        ReviewProposal(
            proposal_id="taxon/one",
            title="Align taxon one",
            summary="Exact scientific-name match",
            evidence=("ebird-row", "gbif-row"),
            confidence=0.9,
        ),
        ReviewProposal(
            proposal_id="taxon-two",
            title="Align taxon two",
            summary="Needs independent review",
            evidence=("ebird-row-2", "gbif-row-2"),
            confidence=0.7,
        ),
    )
    build = ContextBuild(
        build_id="build-1",
        title="Bird context build",
        source_ids=("ebird/source", "gbif"),
        snapshot_id="kitesnap_1",
        proposal_count=2,
    )
    release = WorkbenchRelease(
        release_id="release-1",
        title="Bird guidance",
        status="blocked_on_review",
        build_id=build.build_id,
    )
    return WorkbenchState.create(
        sources=sources,
        builds=(build,),
        proposals=proposals,
        releases=(release,),
    )


def call_wsgi(
    app: WorkbenchApp,
    method: str,
    path: str,
    form: dict[str, str] | None = None,
    *,
    include_csrf: bool = True,
) -> tuple[str, dict[str, str], str]:
    submitted = dict(form or {})
    if method.upper() == "POST" and include_csrf:
        submitted.setdefault("csrf_token", app.csrf_token)
    encoded = urlencode(submitted).encode("utf-8")
    environ: dict[str, object] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(encoded)),
        "wsgi.input": BytesIO(encoded),
    }
    observed: dict[str, object] = {}

    def start_response(status, headers):  # noqa: ANN001
        observed["status"] = status
        observed["headers"] = dict(headers)

    body = b"".join(app(environ, start_response)).decode("utf-8")
    return str(observed["status"]), observed["headers"], body


class WorkbenchRenderTests(unittest.TestCase):
    def test_all_operator_pages_render_and_dynamic_text_is_escaped(self) -> None:
        state = sample_state()
        expectations = {
            "/inventory": "Inventory",
            "/sources/ebird%2Fsource": "Source identity",
            "/context-build": "Context Build",
            "/reviews": "Review Queue",
            "/releases": "Releases",
        }

        for path, heading in expectations.items():
            with self.subTest(path=path):
                status, page = render_path(state, path)
                self.assertEqual(status, "200 OK")
                self.assertIn(heading, page)

        _, inventory = render_path(state, "/inventory")
        self.assertIn("eBird &lt;observations&gt;", inventory)
        self.assertNotIn("eBird <observations>", inventory)
        _, queue = render_path(state, "/reviews")
        self.assertIn('class="review-grid"', queue)
        self.assertIn("overflow-wrap: anywhere", queue)
        self.assertEqual(queue.count('value="accept"'), 2)
        self.assertEqual(queue.count('value="needs_changes"'), 2)
        self.assertEqual(queue.count('value="reject"'), 2)

    def test_relationship_visual_uses_proposal_titles_for_endpoints(self) -> None:
        observation_id = "proposal-observation-opaque-id"
        species_id = "proposal-species-opaque-id"
        observation = ReviewProposal(
            proposal_id=observation_id,
            title="Concept · eBird Observation",
            summary="One bounded observation.",
            evidence=("ebird-row",),
        )
        species = ReviewProposal(
            proposal_id=species_id,
            title="Concept · Species",
            summary="One shared species concept.",
            evidence=("ebird-row", "gbif-row"),
        )
        relationship = ReviewProposal(
            proposal_id="relationship-observation-species",
            title="Relationship · Observation describes Species",
            summary="An observation describes a species.",
            kind="relationship",
            evidence=("ebird-row",),
            claim={
                "name": "Observation describes Species",
                "source_concept_id": observation_id,
                "target_concept_id": species_id,
                "cardinality": "many to one",
                "source_mappings": [],
            },
        )
        state = WorkbenchState.create(
            proposals=(observation, species, relationship),
        )

        _status, page = render_path(state, "/reviews")

        self.assertIn("<strong>From</strong>Concept · eBird Observation", page)
        self.assertIn("<strong>To</strong>Concept · Species", page)
        self.assertNotIn(
            f"<strong>From</strong>{observation_id}",
            page,
        )
        self.assertNotIn(
            f"<strong>To</strong>{species_id}",
            page,
        )

    def test_source_and_unknown_routes_are_distinct(self) -> None:
        state = sample_state()
        status, detail = render_path(state, "/sources/ebird%2Fsource")
        self.assertEqual(status, "200 OK")
        self.assertIn("fixture://local/ebird-v1", detail)
        self.assertIn("Optional search projection", detail)
        status, missing = render_path(state, "/sources/missing")
        self.assertEqual(status, "404 Not Found")
        self.assertIn("does not exist", missing)


class WorkbenchActionTests(unittest.TestCase):
    def test_forged_accept_post_cannot_bypass_dependency_gate(self) -> None:
        state = sample_state()
        state.proposals["taxon-two"] = replace(
            state.proposals["taxon-two"],
            dependencies=("taxon/one",),
        )
        app = WorkbenchApp(state)

        status, _headers, page = call_wsgi(
            app,
            "POST",
            "/reviews/taxon-two/decision",
            {"decision": "accept", "rationale": "Bypass the disabled button."},
        )

        self.assertEqual(status, "400 Bad Request")
        self.assertIn("dependency", page)
        self.assertEqual(state.proposals["taxon-two"].status, "pending")

    def test_cross_site_post_without_session_token_is_blocked(self) -> None:
        state = sample_state()
        status, headers, page = call_wsgi(
            WorkbenchApp(state),
            "POST",
            "/reviews/taxon-two/decision",
            {"decision": "accept", "rationale": "Forged cross-site form."},
            include_csrf=False,
        )

        self.assertEqual(status, "403 Forbidden")
        self.assertIn("form token", page)
        self.assertEqual(state.proposals["taxon-two"].status, "pending")
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_each_review_action_changes_only_its_target_proposal(self) -> None:
        state = sample_state()
        app = WorkbenchApp(state)

        status, headers, body = call_wsgi(
            app,
            "POST",
            "/reviews/taxon%2Fone/decision",
            {"decision": "accept", "rationale": "Evidence agrees."},
        )

        self.assertEqual(status, "303 See Other")
        self.assertEqual(headers["Location"], "/reviews")
        self.assertEqual(body, "")
        self.assertEqual(state.proposals["taxon/one"].status, "accepted")
        self.assertEqual(state.proposals["taxon-two"].status, "pending")

        status, _headers, _body = call_wsgi(
            app,
            "POST",
            "/reviews/taxon-two/decision",
            {"decision": "needs_changes", "rationale": "Validate the key."},
        )
        self.assertEqual(status, "303 See Other")
        self.assertEqual(state.proposals["taxon/one"].status, "accepted")
        self.assertEqual(state.proposals["taxon-two"].status, "needs_changes")

    def test_invalid_review_action_fails_without_mutating_state(self) -> None:
        state = sample_state()
        status, _headers, page = call_wsgi(
            WorkbenchApp(state),
            "POST",
            "/reviews/taxon-two/decision",
            {"decision": "publish", "rationale": "Unsupported action."},
        )

        self.assertEqual(status, "400 Bad Request")
        self.assertIn("unsupported review action", page)
        self.assertTrue(all(item.status == "pending" for item in state.proposals.values()))

    def test_decision_is_immutable_and_requires_a_rationale(self) -> None:
        state = sample_state()
        app = WorkbenchApp(state)

        status, _headers, page = call_wsgi(
            app,
            "POST",
            "/reviews/taxon-two/decision",
            {"decision": "accept"},
        )
        self.assertEqual(status, "400 Bad Request")
        self.assertIn("rationale", page)

        call_wsgi(
            app,
            "POST",
            "/reviews/taxon-two/decision",
            {"decision": "accept", "rationale": "Exact evidence match."},
        )
        status, _headers, page = call_wsgi(
            app,
            "POST",
            "/reviews/taxon-two/decision",
            {"decision": "reject", "rationale": "Changed my mind."},
        )
        self.assertEqual(status, "400 Bad Request")
        self.assertIn("immutable decision", page)
        self.assertEqual(state.proposals["taxon-two"].status, "accepted")

    def test_export_handler_is_explicit_and_records_its_local_path(self) -> None:
        state = sample_state()
        state.export_enabled = True
        state.decide(
            "taxon/one",
            "accept",
            rationale="Evidence agrees.",
        )
        app = WorkbenchApp(state, export_handler=lambda: "/tmp/context-export.json")

        status, headers, _body = call_wsgi(app, "POST", "/releases/export")

        self.assertEqual(status, "303 See Other")
        self.assertEqual(headers["Location"], "/releases")
        self.assertEqual(state.last_export_path, "/tmp/context-export.json")


if __name__ == "__main__":
    unittest.main()
