"""A small, local-only operator workbench for governed context rehearsals.

The workbench intentionally has no provider, database, authentication, or model
dependencies.  It renders an in-memory view as HTML and exposes one bounded
mutation: recording an operator decision on one review proposal.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from html import escape
import re
import secrets
from threading import RLock
from typing import Callable, Iterable, Mapping
from urllib.parse import parse_qs, quote, unquote


REVIEW_STATUSES = {"pending", "accepted", "needs_changes", "rejected"}
REVIEW_ACTIONS = {
    "accept": "accepted",
    "needs_changes": "needs_changes",
    "reject": "rejected",
}
_DECISION_PATH = re.compile(r"^/reviews/([^/]+)/decision$")


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True)
class WorkbenchSource:
    """One source version visible to a local Kite operator."""

    source_id: str
    title: str
    kind: str
    version_id: str
    status: str = "active"
    summary: str = ""
    durable_locator: str = ""
    projection_target: str = ""
    local_binding: str = ""
    provenance: tuple[str, ...] = ()
    coverage: str = "unknown"
    projection_health: str = "not_projected"

    def __post_init__(self) -> None:
        for name in ("source_id", "title", "kind", "version_id", "status"):
            _required_text(getattr(self, name), name)


@dataclass(frozen=True)
class ContextBuild:
    """A bounded context-build run and its current operator-visible state."""

    build_id: str
    title: str
    source_ids: tuple[str, ...]
    status: str = "ready_for_review"
    summary: str = ""
    snapshot_id: str = ""
    proposal_count: int = 0
    evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _required_text(self.build_id, "build_id")
        _required_text(self.title, "title")
        _required_text(self.status, "status")
        if not self.source_ids:
            raise ValueError("a context build requires at least one source")
        if self.proposal_count < 0:
            raise ValueError("proposal_count must be non-negative")


@dataclass(frozen=True)
class WorkbenchEvidence:
    envelope_id: str
    source_asset_id: str
    source_version_id: str
    retrieval_mode: str
    excerpt: str
    content_hash: str

    def __post_init__(self) -> None:
        for name in (
            "envelope_id",
            "source_asset_id",
            "source_version_id",
            "retrieval_mode",
            "excerpt",
            "content_hash",
        ):
            _required_text(getattr(self, name), name)


@dataclass(frozen=True)
class ReviewProposal:
    """One proposal whose decision is independent from every other proposal."""

    proposal_id: str
    title: str
    summary: str
    evidence: tuple[str, ...]
    kind: str = "concept"
    confidence: float | None = None
    status: str = "pending"
    dependencies: tuple[str, ...] = ()
    validation_requirements: tuple[str, ...] = ()
    contradicting_evidence: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    claim: dict[str, object] = field(default_factory=dict)
    evidence_details: tuple[WorkbenchEvidence, ...] = ()
    expected_dependency_revisions: tuple[str, ...] = ()
    decision_rationale: str = ""
    decision_id: str = ""
    decision_reviewer_id: str = ""
    decision_at: str = ""
    proposal_revision_id: str = ""
    generator_label: str = ""
    confidence_rationale: str = ""

    def __post_init__(self) -> None:
        for name in ("proposal_id", "title", "summary", "kind"):
            _required_text(getattr(self, name), name)
        if not self.evidence:
            raise ValueError("a review proposal requires evidence")
        if self.status not in REVIEW_STATUSES:
            raise ValueError(f"status must be one of {sorted(REVIEW_STATUSES)}")
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        if set(self.evidence) & set(self.contradicting_evidence):
            raise ValueError("supporting and contradicting evidence must be disjoint")
        if self.status != "pending" and not self.decision_rationale:
            raise ValueError("a reviewed proposal requires a decision rationale")


@dataclass(frozen=True)
class WorkbenchRelease:
    """A non-publishing release candidate displayed by the workbench."""

    release_id: str
    title: str
    status: str = "draft"
    summary: str = ""
    build_id: str = ""
    manifest_id: str = ""
    validation_status: str = "not_validated"

    def __post_init__(self) -> None:
        for name in ("release_id", "title", "status"):
            _required_text(getattr(self, name), name)


@dataclass
class WorkbenchState:
    """Thread-safe in-memory state; persistence remains outside this bootstrap."""

    sources: dict[str, WorkbenchSource] = field(default_factory=dict)
    builds: dict[str, ContextBuild] = field(default_factory=dict)
    proposals: dict[str, ReviewProposal] = field(default_factory=dict)
    releases: dict[str, WorkbenchRelease] = field(default_factory=dict)
    export_enabled: bool = False
    last_export_path: str = ""
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    @classmethod
    def create(
        cls,
        *,
        sources: Iterable[WorkbenchSource] = (),
        builds: Iterable[ContextBuild] = (),
        proposals: Iterable[ReviewProposal] = (),
        releases: Iterable[WorkbenchRelease] = (),
    ) -> "WorkbenchState":
        state = cls()
        state.sources = _unique_by_id(sources, "source_id")
        state.builds = _unique_by_id(builds, "build_id")
        state.proposals = _unique_by_id(proposals, "proposal_id")
        state.releases = _unique_by_id(releases, "release_id")
        return state

    def decide(
        self,
        proposal_id: str,
        action: str,
        *,
        rationale: str,
        decision_id: str = "",
    ) -> ReviewProposal:
        """Record one proposal decision without changing adjacent queue items."""

        try:
            status = REVIEW_ACTIONS[action]
        except KeyError as exc:
            raise ValueError(f"unsupported review action: {action!r}") from exc
        with self._lock:
            try:
                current = self.proposals[proposal_id]
            except KeyError as exc:
                raise KeyError(f"unknown proposal: {proposal_id}") from exc
            if current.status != "pending":
                if (
                    current.status == status
                    and current.decision_rationale == rationale.strip()
                    and current.decision_id == decision_id.strip()
                ):
                    return current
                raise ValueError("a proposal revision already has an immutable decision")
            if action == "accept":
                blocked = [
                    dependency
                    for dependency in current.dependencies
                    if dependency not in self.proposals
                    or self.proposals[dependency].status != "accepted"
                ]
                if blocked:
                    raise ValueError(
                        "acceptance requires every proposal dependency to be accepted"
                    )
            rationale = _required_text(rationale, "decision rationale")
            updated = replace(
                current,
                status=status,
                decision_rationale=rationale,
                decision_id=decision_id.strip(),
            )
            self.proposals[proposal_id] = updated
            return updated

    def reflect_decision(
        self,
        proposal_id: str,
        action: str,
        *,
        rationale: str,
        decision_id: str,
        reviewer_id: str = "",
        decided_at: str = "",
    ) -> ReviewProposal:
        """Project one authoritative repository decision into operator state."""

        try:
            status = REVIEW_ACTIONS[action]
        except KeyError as exc:
            raise ValueError(f"unsupported review action: {action!r}") from exc
        with self._lock:
            try:
                current = self.proposals[proposal_id]
            except KeyError as exc:
                raise KeyError(f"unknown proposal: {proposal_id}") from exc
            updated = replace(
                current,
                status=status,
                decision_rationale=_required_text(rationale, "decision rationale"),
                decision_id=_required_text(decision_id, "decision ID"),
                decision_reviewer_id=_required_text(reviewer_id, "reviewer ID"),
                decision_at=_required_text(decided_at, "decision timestamp"),
            )
            self.proposals[proposal_id] = updated
            return updated


def _unique_by_id(items: Iterable[object], attribute: str) -> dict[str, object]:
    indexed: dict[str, object] = {}
    for item in items:
        key = str(getattr(item, attribute))
        if key in indexed:
            raise ValueError(f"duplicate {attribute}: {key}")
        indexed[key] = item
    return indexed


_DISPLAY_LABELS = {
    "buoy_projection": "Search projection",
    "direct_sql": "Read directly from source",
    "not_projected_direct_sql": "Read directly from source",
    "simulated_fixture_only": "Local search preview",
    "business_key": "Business key",
    "dv_mapping": "Data Vault component",
}


def _display_status(value: str) -> str:
    return _DISPLAY_LABELS.get(value, value.replace("_", " ").title())


def _badge(value: str) -> str:
    safe = escape(value, quote=True)
    return f'<span class="badge badge-{safe}">{escape(_display_status(value))}</span>'


def _layout(title: str, active: str, body: str) -> str:
    navigation = (
        ("Inventory", "/inventory"),
        ("Context Build", "/context-build"),
        ("Review Queue", "/reviews"),
        ("Releases", "/releases"),
    )
    links = "".join(
        f'<a href="{href}" class="{"active" if label == active else ""}">{label}</a>'
        for label, href in navigation
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} · Kite Workbench</title>
  <style>
    :root {{ color-scheme: light; font-family: ui-sans-serif, system-ui, sans-serif; color: #1c2927; background: #f4f7f5; }}
    body {{ margin: 0; }}
    header {{ background: #153f3a; color: white; padding: 1.1rem 2rem; }}
    header strong {{ letter-spacing: .03em; }}
    nav {{ display: flex; gap: .4rem; margin-top: .8rem; flex-wrap: wrap; }}
    nav a {{ color: #d9eeea; padding: .45rem .7rem; border-radius: .4rem; text-decoration: none; }}
    nav a.active, nav a:hover {{ color: #153f3a; background: #d9eeea; }}
    main {{ max-width: 70rem; margin: 0 auto; padding: 2rem; }}
    h1 {{ margin-top: 0; }}
    .lede {{ color: #53635f; max-width: 52rem; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(18rem, 1fr)); gap: 1rem; }}
    .review-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 31rem), 1fr)); gap: 1rem; }}
    .card {{ min-width: 0; overflow-wrap: anywhere; background: white; border: 1px solid #d6dfdc; border-radius: .7rem; padding: 1rem; box-shadow: 0 1px 2px #153f3a0d; }}
    .card h2 {{ margin: 0 0 .4rem; font-size: 1.05rem; }}
    .meta {{ color: #60706c; font-size: .9rem; overflow-wrap: anywhere; }}
    .badge {{ display: inline-block; border-radius: 999px; padding: .2rem .55rem; background: #e7eeec; font-size: .78rem; }}
    .badge-accepted, .badge-active {{ background: #d8f2e4; color: #155b38; }}
    .badge-rejected {{ background: #f8dedd; color: #8a2525; }}
    .badge-needs_changes {{ background: #fff0c9; color: #765411; }}
    table {{ width: 100%; border-collapse: collapse; background: white; }}
    th, td {{ text-align: left; padding: .75rem; border-bottom: 1px solid #dfe6e4; vertical-align: top; }}
    th {{ color: #53635f; font-size: .82rem; text-transform: uppercase; letter-spacing: .04em; }}
    button {{ border: 1px solid #9caeaa; background: white; border-radius: .4rem; padding: .45rem .7rem; cursor: pointer; }}
    button[value=accept] {{ background: #17684a; color: white; border-color: #17684a; }}
    button[value=reject] {{ color: #922d2d; border-color: #c88f8f; }}
    button:disabled {{ cursor: not-allowed; opacity: .45; }}
    .actions {{ display: flex; gap: .5rem; flex-wrap: wrap; margin-top: .8rem; }}
    .rationale {{ flex: 1 0 100%; font-weight: 650; }}
    textarea {{ box-sizing: border-box; display: block; width: 100%; margin-top: .35rem; padding: .55rem; border: 1px solid #9caeaa; border-radius: .4rem; font: inherit; }}
    .dependency-warning {{ padding: .65rem; border-left: .25rem solid #c28a20; background: #fff8e7; }}
    .decision {{ margin-top: .8rem; padding: .75rem; border-left: .25rem solid #5d7771; background: #f1f6f4; }}
    .claim-visual {{ display: flex; align-items: stretch; gap: .6rem; flex-wrap: wrap; margin: .75rem 0; }}
    .claim-node {{ min-width: 0; overflow-wrap: anywhere; flex: 1 1 12rem; border: 1px solid #b9cbc6; border-radius: .6rem; padding: .75rem; background: #f7fbfa; }}
    .claim-node strong {{ display: block; margin-bottom: .3rem; }}
    .claim-arrow {{ align-self: center; color: #48655e; font-size: 1.3rem; }}
    .caution {{ border-left: .25rem solid #c28a20; background: #fff8e7; padding: .65rem; }}
    code {{ overflow-wrap: anywhere; }}
  </style>
</head>
<body>
  <header><strong>Kite operator workbench · local evaluation only</strong><nav aria-label="Workbench">{links}</nav></header>
  <main>{body}</main>
</body>
</html>
"""


def render_inventory(state: WorkbenchState) -> str:
    cards: list[str] = []
    for source in sorted(state.sources.values(), key=lambda item: (item.title, item.source_id)):
        href = f"/sources/{quote(source.source_id, safe='')}"
        cards.append(
            '<article class="card">'
            f"<h2><a href=\"{href}\">{escape(source.title)}</a></h2>"
            f"{_badge(source.status)}"
            f'<p>{escape(source.summary or "No source summary recorded.")}</p>'
            f'<div class="meta">{escape(_display_status(source.kind))} · coverage {escape(_display_status(source.coverage))} · '
            f'projection {escape(_display_status(source.projection_health))}<br><code>{escape(source.version_id)}</code></div>'
            "</article>"
        )
    body = (
        "<h1>Inventory</h1>"
        '<p class="lede">Registered source versions and their active projection state.</p>'
        f'<section class="grid">{"".join(cards) or "<p>No sources registered.</p>"}</section>'
    )
    return _layout("Inventory", "Inventory", body)


def render_source_detail(source: WorkbenchSource) -> str:
    provenance = "".join(f"<li><code>{escape(item)}</code></li>" for item in source.provenance)
    body = (
        f"<h1>{escape(source.title)}</h1>"
        f"<p>{_badge(source.status)}</p>"
        f'<p class="lede">{escape(source.summary or "No source summary recorded.")}</p>'
        '<section class="card">'
        "<h2>Source identity</h2>"
        f"<p><strong>ID</strong><br><code>{escape(source.source_id)}</code></p>"
        f"<p><strong>Version</strong><br><code>{escape(source.version_id)}</code></p>"
        f"<p><strong>Kind</strong><br>{escape(_display_status(source.kind))}</p>"
        f"<p><strong>Coverage</strong><br>{escape(_display_status(source.coverage))}</p>"
        f"<p><strong>Projection health</strong><br>{escape(_display_status(source.projection_health))}</p>"
        f"<p><strong>Durable source record</strong><br><code>{escape(source.durable_locator or 'Not recorded')}</code></p>"
        f"<p><strong>Local evaluation binding</strong><br><code>{escape(source.local_binding or 'Not bound in this session')}</code></p>"
        f"<p><strong>Optional search projection</strong><br><code>{escape(source.projection_target or 'None — read directly')}</code></p>"
        f"<h2>Provenance</h2><ul>{provenance or '<li>Not recorded</li>'}</ul>"
        "</section>"
    )
    return _layout(f"Source · {source.title}", "Inventory", body)


def render_context_builds(state: WorkbenchState) -> str:
    cards: list[str] = []
    for build in sorted(state.builds.values(), key=lambda item: (item.title, item.build_id)):
        source_links = ", ".join(
            f'<a href="/sources/{quote(source_id, safe="")}">{escape(source_id)}</a>'
            for source_id in build.source_ids
        )
        evidence = "".join(f"<li><code>{escape(item)}</code></li>" for item in build.evidence)
        cards.append(
            '<article class="card">'
            f"<h2>{escape(build.title)}</h2>{_badge(build.status)}"
            f'<p>{escape(build.summary or "No build summary recorded.")}</p>'
            f'<p class="meta">Sources: {source_links}</p>'
            f'<p class="meta">Snapshot: <code>{escape(build.snapshot_id or "not created")}</code><br>'
            f"Proposals: {build.proposal_count}</p>"
            f"<h3>Evidence selection</h3><ul>{evidence or '<li>No evidence selected</li>'}</ul></article>"
        )
    body = (
        "<h1>Context Build</h1>"
        '<p class="lede">Evidence-frozen cross-source builds awaiting governed review.</p>'
        f'<section class="grid">{"".join(cards) or "<p>No context builds recorded.</p>"}</section>'
    )
    return _layout("Context Build", "Context Build", body)


def _render_claim(
    proposal: ReviewProposal,
    proposals: Mapping[str, ReviewProposal],
) -> str:
    """Render one typed claim as a compact operator-facing comparison."""

    claim = proposal.claim

    def value(name: str, fallback: str = "Not recorded") -> str:
        raw = claim.get(name)
        return str(raw) if isinstance(raw, (str, int, float)) and str(raw) else fallback

    def proposal_title(name: str) -> str:
        identifier = value(name)
        referenced = proposals.get(identifier)
        return referenced.title if referenced is not None else identifier

    mappings = claim.get("source_mappings")
    mapping_rows: list[str] = []
    if isinstance(mappings, list):
        for mapping in mappings:
            if not isinstance(mapping, dict):
                continue
            mapping_rows.append(
                "<li>"
                f"<strong>{escape(str(mapping.get('source_asset_id', 'Unknown source')))}</strong> — "
                f"{escape(str(mapping.get('role', 'Unspecified role')))}"
                f'<div class="meta">Recorded field <code>{escape(str(mapping.get("path", "Not recorded")))}</code></div>'
                "</li>"
            )
    mapping_view = (
        "<h4>Where this appears in the sources</h4><ul>"
        + ("".join(mapping_rows) or "<li>No source mapping recorded</li>")
        + "</ul>"
    )

    if proposal.kind == "concept":
        visual = (
            '<div class="claim-visual"><div class="claim-node">'
            f"<strong>{escape(value('name'))}</strong>"
            f"{escape(value('definition'))}</div></div>"
        )
    elif proposal.kind == "relationship":
        visual = (
            '<div class="claim-visual">'
            f'<div class="claim-node"><strong>From</strong>{escape(proposal_title("source_concept_id"))}</div>'
            '<div class="claim-arrow" aria-hidden="true">→</div>'
            f'<div class="claim-node"><strong>{escape(value("name"))}</strong>{escape(value("cardinality"))}</div>'
            '<div class="claim-arrow" aria-hidden="true">→</div>'
            f'<div class="claim-node"><strong>To</strong>{escape(proposal_title("target_concept_id"))}</div>'
            "</div>"
        )
    elif proposal.kind == "taxonomy":
        visual = (
            '<div class="claim-visual">'
            f'<div class="claim-node"><strong>Source label</strong>{escape(value("source_value"))}</div>'
            '<div class="claim-arrow" aria-hidden="true">↔</div>'
            f'<div class="claim-node"><strong>Proposed match</strong>{escape(value("target_value"))}</div>'
            "</div>"
            f'<p class="caution"><strong>Match rule:</strong> {escape(value("match_rule"))}</p>'
        )
    elif proposal.kind == "business_key":
        visual = (
            '<div class="claim-visual">'
            f'<div class="claim-node"><strong>Candidate identity</strong>{escape(value("expression"))}</div>'
            f'<div class="claim-node"><strong>Normalization</strong>{escape(value("normalization"))}</div>'
            f'<div class="claim-node"><strong>Scope</strong>{escape(value("scope"))}</div>'
            "</div>"
            '<p class="caution">This is a candidate only. Acceptance requires evidence of uniqueness and stability.</p>'
        )
    elif proposal.kind == "dv_mapping":
        components = claim.get("components")
        component = components[0] if isinstance(components, list) and components else {}
        if not isinstance(component, dict):
            component = {}
        visual = (
            '<div class="claim-visual"><div class="claim-node">'
            f"<strong>{escape(str(component.get('component_type', 'Data Vault component')).title())} candidate</strong>"
            f"{escape(str(component.get('name', 'Unnamed component')))}"
            f'<div class="meta">{escape(str(component.get("component_id", "No component ID")))}</div>'
            "</div></div>"
            '<p class="caution">This decision covers only this one implementation component.</p>'
        )
    else:
        visual = '<p class="caution">No operator preview is available for this claim type.</p>'
    return visual + mapping_view


def render_review_queue(state: WorkbenchState, *, csrf_token: str = "") -> str:
    cards: list[str] = []
    for proposal in sorted(state.proposals.values(), key=lambda item: (item.title, item.proposal_id)):
        details = {item.envelope_id: item for item in proposal.evidence_details}

        def render_evidence(envelope_id: str) -> str:
            detail = details.get(envelope_id)
            if detail is None:
                return f"<li><code>{escape(envelope_id)}</code></li>"
            return (
                '<li class="evidence-item">'
                f"<strong>{escape(detail.source_asset_id)}</strong> "
                f"{_badge(detail.retrieval_mode)}"
                f"<p>{escape(detail.excerpt)}</p>"
                f'<div class="meta">Version <code>{escape(detail.source_version_id)}</code><br>'
                f'Content <code>{escape(detail.content_hash)}</code><br>'
                f'Envelope <code>{escape(detail.envelope_id)}</code></div></li>'
            )

        evidence = "".join(render_evidence(item) for item in proposal.evidence)
        contradicting = "".join(
            render_evidence(item) for item in proposal.contradicting_evidence
        )
        claim_view = _render_claim(proposal, state.proposals)
        confidence = (
            f"{proposal.confidence:.0%}" if proposal.confidence is not None else "not scored"
        )
        dependency_rows: list[str] = []
        blocked_dependencies: list[str] = []
        for dependency_id in proposal.dependencies:
            dependency = state.proposals.get(dependency_id)
            if dependency is None:
                dependency_rows.append(
                    f"<li><code>{escape(dependency_id)}</code> {_badge('missing')}</li>"
                )
                blocked_dependencies.append(dependency_id)
                continue
            dependency_rows.append(
                f"<li>{escape(dependency.title)} {_badge(dependency.status)}</li>"
            )
            if dependency.status != "accepted":
                blocked_dependencies.append(dependency.title)
        dependencies = "".join(dependency_rows)
        dependency_revisions = "".join(
            f"<li><code>{escape(item)}</code></li>"
            for item in proposal.expected_dependency_revisions
        )
        requirements = "".join(
            f"<li>{escape(item)}</li>" for item in proposal.validation_requirements
        )
        assumptions = "".join(f"<li>{escape(item)}</li>" for item in proposal.assumptions)
        action = f"/reviews/{quote(proposal.proposal_id, safe='')}/decision"
        csrf_field = (
            f'<input type="hidden" name="csrf_token" value="{escape(csrf_token, quote=True)}">'
            if csrf_token
            else ""
        )
        if proposal.status == "pending":
            accept_disabled = " disabled" if blocked_dependencies else ""
            blocker = (
                '<p class="dependency-warning"><strong>Acceptance blocked:</strong> '
                f"first accept {escape(', '.join(blocked_dependencies))}.</p>"
                if blocked_dependencies
                else ""
            )
            controls = (
                blocker
                + f'<form class="actions" method="post" action="{action}">'
                + csrf_field
                + '<label class="rationale">Decision rationale'
                '<textarea name="rationale" rows="2" required '
                'placeholder="What evidence or validation supports this decision?"></textarea></label>'
                f'<button name="decision" value="accept"{accept_disabled} '
                f'aria-label="Accept {escape(proposal.title, quote=True)}">Accept</button>'
                f'<button name="decision" value="needs_changes" '
                f'aria-label="Request changes for {escape(proposal.title, quote=True)}">Needs changes</button>'
                f'<button name="decision" value="reject" '
                f'aria-label="Reject {escape(proposal.title, quote=True)}">Reject</button>'
                "</form>"
            )
        else:
            controls = (
                '<section class="decision"><strong>Recorded decision</strong>'
                f"<p>{escape(proposal.decision_rationale)}</p>"
                + (
                    f'<div class="meta">Decision <code>{escape(proposal.decision_id)}</code><br>'
                    f"Reviewer {escape(proposal.decision_reviewer_id)} · "
                    f"{escape(proposal.decision_at)}</div>"
                    if proposal.decision_id
                    else ""
                )
                + "</section>"
            )
        cards.append(
            '<article class="card">'
            f"<h2>{escape(proposal.title)}</h2>{_badge(proposal.status)}"
            f'<p class="meta">{escape(_display_status(proposal.kind))} · confidence {confidence}</p>'
            f"<p>{escape(proposal.summary)}</p>"
            f"<h3>Claim under review</h3>{claim_view}"
            f'<p class="meta">Proposal revision <code>{escape(proposal.proposal_revision_id or proposal.proposal_id)}</code><br>'
            f"Generated by {escape(proposal.generator_label or 'local bounded rule')}<br>"
            f"Confidence note: {escape(proposal.confidence_rationale or 'Human review remains authoritative.')}</p>"
            f"<h3>Supporting evidence</h3><ul>{evidence}</ul>"
            f"<h3>Contradicting evidence</h3><ul>{contradicting or '<li>None recorded</li>'}</ul>"
            f"<h3>Dependencies</h3><ul>{dependencies or '<li>None</li>'}</ul>"
            f"<h3>Pinned dependency revisions</h3><ul>{dependency_revisions or '<li>None</li>'}</ul>"
            f"<h3>Validation</h3><ul>{requirements or '<li>No additional validation recorded</li>'}</ul>"
            f"<h3>Assumptions</h3><ul>{assumptions or '<li>None recorded</li>'}</ul>"
            f"{controls}</article>"
        )
    body = (
        "<h1>Review Queue</h1>"
        '<p class="lede">Each decision applies only to the proposal shown. Evidence remains visible for every outcome.</p>'
        f'<section class="review-grid">{"".join(cards) or "<p>No proposals awaiting review.</p>"}</section>'
    )
    return _layout("Review Queue", "Review Queue", body)


def render_releases(state: WorkbenchState, *, csrf_token: str = "") -> str:
    accepted = sum(item.status == "accepted" for item in state.proposals.values())
    unresolved = sum(item.status in {"pending", "needs_changes"} for item in state.proposals.values())
    rows: list[str] = []
    for release in sorted(state.releases.values(), key=lambda item: (item.title, item.release_id)):
        rows.append(
            "<tr>"
            f"<td>{escape(release.title)}<div class=\"meta\"><code>{escape(release.release_id)}</code></div></td>"
            f"<td>{_badge(release.status)}</td><td>{escape(release.build_id or '—')}</td>"
            f"<td>{escape(release.summary or 'No release summary recorded.')}"
            f'<div class="meta">Validation: {escape(_display_status(release.validation_status))}<br>'
            f"Manifest: <code>{escape(release.manifest_id or 'not created')}</code></div></td></tr>"
        )
    release_rows = "".join(rows) or '<tr><td colspan="4">No releases recorded.</td></tr>'
    export_control = ""
    if state.export_enabled:
        disabled = " disabled" if accepted == 0 else ""
        export_control = (
            '<form class="card" method="post" action="/releases/export">'
            + (
                f'<input type="hidden" name="csrf_token" value="{escape(csrf_token, quote=True)}">'
                if csrf_token
                else ""
            )
            + '<p><strong>Create a local, export-only manifest</strong></p>'
            '<p class="meta">This records currently accepted claims and cannot publish to a provider or production target.</p>'
            f'<button name="export" value="current"{disabled}>Create local export</button>'
            + (
                f'<p class="meta">Latest file: <code>{escape(state.last_export_path)}</code></p>'
                if state.last_export_path
                else ""
            )
            + "</form>"
        )
    body = (
        "<h1>Releases</h1>"
        '<p class="lede">Local guidance packages only. This workbench never publishes or mutates a production target.</p>'
        f'<p class="card"><strong>{accepted}</strong> accepted proposals · <strong>{unresolved}</strong> unresolved</p>'
        f"{export_control}"
        "<table><thead><tr><th>Release</th><th>Status</th><th>Build</th><th>Summary</th></tr></thead>"
        f"<tbody>{release_rows}</tbody></table>"
    )
    return _layout("Releases", "Releases", body)


def render_error(status: str, message: str) -> str:
    body = f"<h1>{escape(status)}</h1><p>{escape(message)}</p>"
    return _layout(status, "", body)


def render_path(
    state: WorkbenchState,
    path: str,
    *,
    csrf_token: str = "",
) -> tuple[str, str]:
    """Render one GET path and return ``(HTTP status, HTML)``."""

    if path in {"/", "/inventory"}:
        return "200 OK", render_inventory(state)
    if path == "/context-build":
        return "200 OK", render_context_builds(state)
    if path == "/reviews":
        return "200 OK", render_review_queue(state, csrf_token=csrf_token)
    if path == "/releases":
        return "200 OK", render_releases(state, csrf_token=csrf_token)
    if path.startswith("/sources/"):
        source_id = unquote(path.removeprefix("/sources/"))
        source = state.sources.get(source_id)
        if source is not None:
            return "200 OK", render_source_detail(source)
    return "404 Not Found", render_error("Not found", "The requested workbench page does not exist.")


class WorkbenchApp:
    """Minimal WSGI application for local inspection and proposal decisions."""

    max_form_bytes = 8_192

    def __init__(
        self,
        state: WorkbenchState,
        *,
        decision_handler: Callable[[str, str, str], ReviewProposal] | None = None,
        export_handler: Callable[[], str] | None = None,
    ) -> None:
        self.state = state
        self.decision_handler = decision_handler
        self.export_handler = export_handler
        self.csrf_token = secrets.token_urlsafe(32)

    def __call__(self, environ: dict[str, object], start_response):  # noqa: ANN001
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        headers: list[tuple[str, str]] = [
            ("Content-Type", "text/html; charset=utf-8"),
            ("Cache-Control", "no-store"),
            ("Referrer-Policy", "no-referrer"),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
            (
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
            ),
        ]
        if method == "GET":
            status, page = render_path(
                self.state,
                path,
                csrf_token=self.csrf_token,
            )
        elif method == "POST":
            status, page, redirect = self._handle_post(environ, path)
            if redirect is not None:
                headers.append(("Location", redirect))
        else:
            status = "405 Method Not Allowed"
            headers.append(("Allow", "GET, POST"))
            page = render_error("Method not allowed", "Use GET to inspect or POST to record a review decision.")
        payload = page.encode("utf-8")
        headers.append(("Content-Length", str(len(payload))))
        start_response(status, headers)
        return [payload]

    def _handle_post(
        self, environ: dict[str, object], path: str
    ) -> tuple[str, str, str | None]:
        try:
            length = int(str(environ.get("CONTENT_LENGTH", "0") or "0"))
        except ValueError:
            length = -1
        if length < 0 or length > self.max_form_bytes:
            return "400 Bad Request", render_error("Bad request", "Invalid form size."), None
        body_stream = environ.get("wsgi.input")
        body = body_stream.read(length) if hasattr(body_stream, "read") else b""
        try:
            form = parse_qs(body.decode("utf-8"), keep_blank_values=True, strict_parsing=True)
        except (UnicodeDecodeError, ValueError):
            return "400 Bad Request", render_error("Bad request", "Malformed review form."), None
        supplied_tokens = form.get("csrf_token", [])
        if len(supplied_tokens) != 1 or not secrets.compare_digest(
            supplied_tokens[0], self.csrf_token
        ):
            return (
                "403 Forbidden",
                render_error("Request blocked", "The local workbench form token is missing or stale."),
                None,
            )
        if path == "/releases/export":
            if self.export_handler is None:
                return (
                    "404 Not Found",
                    render_error("Not found", "Local export is not enabled for this workbench."),
                    None,
                )
            try:
                self.state.last_export_path = self.export_handler()
            except (KeyError, OSError, RuntimeError, ValueError) as exc:
                return "400 Bad Request", render_error("Export blocked", str(exc)), None
            return "303 See Other", "", "/releases"
        matched = _DECISION_PATH.fullmatch(path)
        if matched is None:
            return "404 Not Found", render_error("Not found", "Unknown workbench action."), None
        decisions = form.get("decision", [])
        if len(decisions) != 1:
            return "400 Bad Request", render_error("Bad request", "Choose exactly one review decision."), None
        rationales = form.get("rationale", [])
        if len(rationales) != 1 or not rationales[0].strip():
            return "400 Bad Request", render_error("Bad request", "Record one decision rationale."), None
        proposal_id = unquote(matched.group(1))
        try:
            if self.decision_handler is None:
                self.state.decide(
                    proposal_id,
                    decisions[0],
                    rationale=rationales[0],
                )
            else:
                self.decision_handler(proposal_id, decisions[0], rationales[0])
        except (KeyError, ValueError) as exc:
            return "400 Bad Request", render_error("Bad request", str(exc)), None
        return "303 See Other", "", "/reviews"
