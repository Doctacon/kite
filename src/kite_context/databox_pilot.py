"""Provider-free Databox bird-context pilot fixtures and rehearsal.

The generator reads caller-selected files from an existing Databox checkout. It
never vendors those inputs into Kite: only bounded, allow-listed derivatives are
held in memory or written to an explicit output directory.  The accompanying
adapter and receipts are unmistakably fixture-only and make no network, model,
or provider calls.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from typing import Iterable, Mapping, Sequence

from kite_context.catalog import InMemoryCatalog, compatible_cards
from kite_context.evidence import EvidenceRef, EvidenceSnapshot
from kite_context.federated import SearchHit, cross_namespace_rrf
from kite_context.models import CorpusCard, EmbeddingContract, IndexReceipt
from kite_context.routing import RouteEntry, hybrid_route
from kite_context.workbench import (
    ContextBuild,
    ReviewProposal,
    WorkbenchRelease,
    WorkbenchSource,
    WorkbenchState,
)


FIXTURE_CONNECTION_ID = "fixture-only-databox"
FIXTURE_REGION = "local-no-provider"
DIRECT_GBIF_NAMESPACE = "direct-sqlite-databox-gbif"
FIXTURE_EMBEDDING = EmbeddingContract("fixture-token-overlap-v1", "float32", 8)
TRANSFORM_VERSION = "databox-birds-v2"
APPROVED_LOCAL_REVIEW = "approved_for_local_test"
REVIEW_STATUSES = frozenset(
    {"pending_operator_review", APPROVED_LOCAL_REVIEW, "rejected"}
)
_TOKEN = re.compile(r"[a-z0-9]+")
_TRAILING_AUTHORSHIP = re.compile(r"\s+\([^()]*\)\s*$")


@dataclass(frozen=True)
class DataboxPilotPaths:
    """Caller-supplied paths; every input must remain inside one checkout."""

    checkout: Path
    ebird_observations: Path
    ebird_taxonomy: Path
    gbif_occurrences: Path
    checkout_revision: str = "UNRECORDED"
    source_observed_at: str = "UNRECORDED"


@dataclass(frozen=True)
class InputProvenance:
    relative_path: str
    sha256: str
    byte_count: int
    record_count: int


@dataclass(frozen=True)
class DocumentRecord:
    """The shared document-shaped row consumed by the fixture adapter."""

    document_id: str
    title: str
    content: str
    source_uri: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class FixtureManifest:
    schema_version: int
    transform_version: str
    checkout_revision: str
    checkout_revision_verified: bool
    checkout_dirty: bool
    source_observed_at: str
    inputs: tuple[InputProvenance, ...]
    input_roles: tuple[tuple[str, str], ...]
    derivative_hashes: tuple[tuple[str, str], ...]
    licenses: tuple[tuple[str, str], ...]
    record_licenses: tuple[str, ...]
    privacy_review_status: str
    license_review_status: str
    policy_reviewer_id: str | None
    policy_reviewed_at: str | None
    privacy_actions: tuple[str, ...]
    excluded_counts: tuple[tuple[str, int], ...]
    limits: tuple[tuple[str, int], ...]
    selected_counts: tuple[tuple[str, int], ...]
    provider_calls: bool = False
    oracle_inputs_used: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "transform_version": self.transform_version,
            "checkout_revision": self.checkout_revision,
            "checkout_revision_verified": self.checkout_revision_verified,
            "checkout_dirty": self.checkout_dirty,
            "source_observed_at": self.source_observed_at,
            "inputs": [asdict(item) for item in self.inputs],
            "input_roles": dict(self.input_roles),
            "derivative_hashes": dict(self.derivative_hashes),
            "licenses": dict(self.licenses),
            "record_licenses": list(self.record_licenses),
            "privacy_review_status": self.privacy_review_status,
            "license_review_status": self.license_review_status,
            "policy_reviewer_id": self.policy_reviewer_id,
            "policy_reviewed_at": self.policy_reviewed_at,
            "privacy_actions": list(self.privacy_actions),
            "excluded_counts": dict(self.excluded_counts),
            "limits": dict(self.limits),
            "selected_counts": dict(self.selected_counts),
            "provider_calls": self.provider_calls,
            "oracle_inputs_used": self.oracle_inputs_used,
            "raw_payload_copied_into_kite": False,
        }

    def content_identity_dict(self) -> dict[str, object]:
        """Return source/derivative identity without mutable policy decisions."""

        payload = self.to_dict()
        for key in (
            "licenses",
            "privacy_review_status",
            "license_review_status",
            "policy_reviewer_id",
            "policy_reviewed_at",
        ):
            payload.pop(key)
        return payload

    @property
    def policy_approved(self) -> bool:
        declarations = dict(self.licenses)
        return (
            self.privacy_review_status == APPROVED_LOCAL_REVIEW
            and self.license_review_status == APPROVED_LOCAL_REVIEW
            and self.policy_reviewer_id is not None
            and self.policy_reviewed_at is not None
            and all(
                value and not value.casefold().startswith("unverified")
                for value in declarations.values()
            )
        )

    def policy_record(self, fixture_id: str) -> dict[str, object]:
        payload: dict[str, object] = {
            "fixture_id": fixture_id,
            "privacy_review_status": self.privacy_review_status,
            "license_review_status": self.license_review_status,
            "license_declarations": dict(self.licenses),
            "record_licenses": list(self.record_licenses),
            "reviewer_id": self.policy_reviewer_id,
            "reviewed_at": self.policy_reviewed_at,
            "approved_for_local_context": self.policy_approved,
        }
        return {
            "policy_review_id": f"kitepolicy_{_sha256(_canonical_json(payload))}",
            **payload,
        }


@dataclass(frozen=True)
class DataboxPilotFixture:
    fixture_id: str
    ebird_document: DocumentRecord
    gbif_relation: tuple[DocumentRecord, ...]
    ebird_scientific_names: tuple[str, ...]
    gbif_scientific_names: tuple[str, ...]
    manifest: FixtureManifest

    def verify_identity(self) -> None:
        expected_derivatives = {
            "ebird_document": _sha256(_canonical_json(self.ebird_document.to_dict())),
            "gbif_relation": _sha256(
                _canonical_json([item.to_dict() for item in self.gbif_relation])
            ),
        }
        expected_derivatives.update(
            {
                f"gbif_row:{item.document_id}": _sha256(
                    _canonical_json(item.to_dict())
                )
                for item in self.gbif_relation
            }
        )
        if dict(self.manifest.derivative_hashes) != expected_derivatives:
            raise ValueError("fixture derivative hashes do not match the sanitized records")
        expected_fixture_id = (
            "databox_fixture_"
            + _sha256(_canonical_json(self.manifest.content_identity_dict()))
        )
        if self.fixture_id != expected_fixture_id:
            raise ValueError("fixture_id does not match the canonical manifest identity")

        taxonomy_section = True
        ebird_names: set[str] = set()
        for line in self.ebird_document.content.splitlines():
            if line == "## Recorded observations":
                taxonomy_section = False
            elif taxonomy_section and line.startswith("### "):
                ebird_names.add(line.removeprefix("### "))
            elif line.startswith("- Scientific name: "):
                ebird_names.add(line.removeprefix("- Scientific name: "))
        gbif_names = {
            item.title.removeprefix("GBIF occurrence · ") for item in self.gbif_relation
        }
        if tuple(sorted(ebird_names, key=str.casefold)) != self.ebird_scientific_names:
            raise ValueError("fixture eBird name index does not match the sanitized document")
        if tuple(sorted(gbif_names, key=str.casefold)) != self.gbif_scientific_names:
            raise ValueError("fixture GBIF name index does not match the sanitized relation")
        if self.manifest.provider_calls or self.manifest.oracle_inputs_used:
            raise ValueError("provider or oracle inputs are invalid for this fixture")

    def require_policy_approval(self) -> None:
        self.verify_identity()
        if not self.manifest.policy_approved:
            raise ValueError(
                "privacy and license review must be explicitly approved with "
                "reviewer evidence before routing, activation, or context review"
            )


@dataclass(frozen=True)
class DuckDBMaterialization:
    database_path: Path
    relation: str
    row_count: int
    logical_hash: str


@dataclass(frozen=True)
class SQLiteMaterialization:
    database_path: Path
    relation: str
    row_count: int
    logical_hash: str


@dataclass(frozen=True)
class PilotProposal:
    proposal_id: str
    title: str
    summary: str
    kind: str
    claim: Mapping[str, object]
    confidence: float
    evidence: tuple[str, ...]
    dependencies: tuple[str, ...] = ()
    validation_requirements: tuple[str, ...] = ()


@dataclass(frozen=True)
class PilotRehearsal:
    fixture: DataboxPilotFixture
    receipts: tuple[IndexReceipt, ...]
    cards: tuple[CorpusCard, ...]
    route: tuple[RouteEntry, ...]
    hits: tuple[SearchHit, ...]
    snapshot: EvidenceSnapshot
    proposals: tuple[PilotProposal, ...]
    workbench: WorkbenchState
    direct_relation_locator: str
    retrieval_modes: tuple[str, ...]


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _timestamp(value: object, *, field_name: str) -> str:
    text = _text(value)
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _first(record: Mapping[str, object], *names: str) -> str:
    folded = {str(key).casefold(): value for key, value in record.items()}
    for name in names:
        value = _text(folded.get(name.casefold()))
        if value:
            return value
    return ""


def _boolean_flag(record: Mapping[str, object], *names: str) -> bool:
    folded = {str(key).casefold(): value for key, value in record.items()}
    for name in names:
        key = name.casefold()
        if key not in folded:
            continue
        value = folded[key]
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in {0, 1}:
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().casefold()
            if normalized in {"true", "yes", "1"}:
                return True
            if normalized in {"false", "no", "0", ""}:
                return False
        raise ValueError(f"{name} must be an explicit boolean value")
    return False


def _normalized_scientific_name(value: str) -> str:
    """Normalize only presentation authorship; never infer synonym equivalence."""

    return _TRAILING_AUTHORSHIP.sub("", value.strip()).casefold()


_BLINDED_INPUT_BLOCKED_TOKENS = frozenset(
    {
        "analytics",
        "conformed",
        "dictionary",
        "dictionaries",
        "golden",
        "model",
        "models",
        "ontology",
        "ontologies",
        "oracle",
        "semantic",
        "semantics",
        "transform",
        "transformation",
        "transformations",
        "transforms",
    }
)


def _resolve_input(
    checkout: Path,
    value: Path,
    *,
    role: str,
    provider: str,
) -> Path:
    """Resolve one raw provider capture and reject known evaluation-oracle paths.

    This is an enforceable path/provenance boundary, not a claim that arbitrary
    file contents can be proven free of prior human conclusions.
    """

    root = checkout.expanduser().resolve(strict=True)
    candidate = value if value.is_absolute() else root / value
    resolved = candidate.expanduser().resolve(strict=True)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"pilot input must be inside the Databox checkout: {value}") from exc
    if not resolved.is_file():
        raise ValueError(f"pilot input must be a regular file: {value}")
    relative = resolved.relative_to(root).as_posix()
    tokens = {
        token
        for token in re.split(r"[^a-z0-9]+", relative.casefold())
        if token
    }
    if provider.casefold() not in tokens:
        raise ValueError(
            f"{role} must identify a raw {provider} capture inside the Databox checkout"
        )
    blocked = sorted(tokens & _BLINDED_INPUT_BLOCKED_TOKENS)
    if blocked:
        raise ValueError(
            f"{role} cannot use a Databox model, ontology, or evaluation-oracle path "
            f"during blinded preparation (blocked token: {blocked[0]})"
        )
    if resolved.suffix.casefold() not in {".json", ".yaml", ".yml"}:
        raise ValueError(f"{role} must be a JSON or VCR YAML capture")
    return resolved


def _extract_records(value: object, *, preferred_keys: Sequence[str]) -> list[dict[str, object]]:
    if isinstance(value, list):
        if all(isinstance(item, Mapping) for item in value):
            return [dict(item) for item in value]
        raise ValueError("cassette record arrays must contain JSON objects")
    if not isinstance(value, Mapping):
        raise ValueError("cassette JSON must contain an object or array")
    folded = {str(key).casefold(): item for key, item in value.items()}
    for key in preferred_keys:
        if key.casefold() in folded:
            return _extract_records(folded[key.casefold()], preferred_keys=preferred_keys)
    for wrapper in ("body", "response", "payload"):
        nested = folded.get(wrapper)
        if isinstance(nested, str):
            try:
                return _extract_records(json.loads(nested), preferred_keys=preferred_keys)
            except json.JSONDecodeError:
                continue
        if isinstance(nested, (Mapping, list)):
            try:
                return _extract_records(nested, preferred_keys=preferred_keys)
            except ValueError:
                continue
    raise ValueError(f"could not find records under any of {list(preferred_keys)}")


def _vcr_response_bodies(raw: bytes, *, filename: str) -> tuple[object, ...]:
    """Extract JSON response bodies from the narrow VCR YAML shape Databox records.

    This is deliberately not a general YAML parser. It recognizes only the
    response ``body.string`` scalar emitted by VCR.py and then delegates all
    payload interpretation to ``json.loads``. Unknown YAML constructs fail
    closed instead of being guessed.
    """

    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError(f"pilot cassette must be UTF-8: {filename}") from exc

    def indentation(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def block_end(start: int, parent_indentation: int) -> int:
        candidate = start + 1
        while candidate < len(lines):
            line = lines[candidate]
            if line.strip() and indentation(line) <= parent_indentation:
                break
            candidate += 1
        return candidate

    bodies: list[object] = []
    for response_index, response_line in enumerate(lines):
        response_match = re.match(
            r"^(\s*)(?:-\s+)?response:\s*$",
            response_line,
        )
        if response_match is None:
            continue
        response_indentation = len(response_match.group(1))
        response_end = block_end(response_index, response_indentation)
        body_index: int | None = None
        body_indentation = 0
        for candidate in range(response_index + 1, response_end):
            body_match = re.match(r"^(\s*)body:\s*$", lines[candidate])
            if body_match is not None:
                body_index = candidate
                body_indentation = len(body_match.group(1))
                break
        if body_index is None or body_indentation <= response_indentation:
            continue
        body_end = min(block_end(body_index, body_indentation), response_end)
        string_index: int | None = None
        string_match: re.Match[str] | None = None
        for candidate in range(body_index + 1, body_end):
            matched = re.match(r"^(\s*)string:\s*(.*)$", lines[candidate])
            if matched is not None and len(matched.group(1)) > body_indentation:
                string_index = candidate
                string_match = matched
                break
        if string_index is None or string_match is None:
            continue
        string_indentation = len(string_match.group(1))
        pieces = [string_match.group(2).strip()]
        candidate = string_index + 1
        while candidate < body_end:
            line = lines[candidate]
            if line.strip() and indentation(line) <= string_indentation:
                break
            pieces.append(line.strip())
            candidate += 1
        scalar = " ".join(pieces).strip()
        if len(scalar) < 2:
            raise ValueError(f"VCR response body is empty or unsupported: {filename}")
        if scalar.startswith("'") and scalar.endswith("'"):
            body_text = scalar[1:-1].replace("''", "'")
        elif scalar.startswith('"') and scalar.endswith('"'):
            try:
                decoded = json.loads(scalar)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"VCR response body has invalid quoted text: {filename}"
                ) from exc
            if not isinstance(decoded, str):
                raise ValueError(f"VCR response body must decode to text: {filename}")
            body_text = decoded
        else:
            raise ValueError(
                f"VCR response body must be a quoted JSON scalar: {filename}"
            )
        try:
            bodies.append(json.loads(body_text))
        except json.JSONDecodeError as exc:
            raise ValueError(f"VCR response body must contain JSON: {filename}") from exc
    if not bodies:
        raise ValueError(f"could not find a VCR response body in {filename}")
    return tuple(bodies)


def _load_records(path: Path, *, preferred_keys: Sequence[str]) -> tuple[bytes, list[dict[str, object]]]:
    raw = path.read_bytes()
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        payloads = _vcr_response_bodies(raw, filename=path.name)
        failures: list[ValueError] = []
        for candidate in payloads:
            try:
                return raw, _extract_records(
                    candidate, preferred_keys=preferred_keys
                )
            except ValueError as exc:
                failures.append(exc)
        raise ValueError(
            f"no VCR response in {path.name} contained the requested records"
        ) from failures[-1]
    return raw, _extract_records(payload, preferred_keys=preferred_keys)


def _checkout_revision_state(checkout: Path, declared_revision: str) -> tuple[bool, bool]:
    """Verify a real Git checkout locally; synthetic test directories remain explicit."""

    command = ["git", "-C", str(checkout)]
    probe = subprocess.run(
        [*command, "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return False, False
    head = subprocess.run(
        [*command, "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    ).stdout.strip()
    declared = subprocess.run(
        [*command, "rev-parse", "--verify", f"{declared_revision}^{{commit}}"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if declared.returncode != 0 or declared.stdout.strip() != head:
        raise ValueError("checkout_revision must resolve to the supplied Databox checkout HEAD")
    status = subprocess.run(
        [*command, "status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    return True, bool(status.stdout.strip())


def _stable_id(prefix: str, value: object) -> str:
    return f"{prefix}_{_sha256(_canonical_json(value))[:16]}"


def _date_only(value: str) -> str:
    return re.split(r"[T\s]", value.strip(), maxsplit=1)[0]


def _sanitize_taxa(
    records: Iterable[Mapping[str, object]], *, limit: int
) -> tuple[list[dict[str, str]], int]:
    sanitized: dict[tuple[str, str], dict[str, str]] = {}
    private_records_excluded = 0
    for record in records:
        if _boolean_flag(record, "locationPrivate", "locPrivate"):
            private_records_excluded += 1
            continue
        scientific_name = _first(record, "sciName", "scientificName", "scientific_name")
        if not scientific_name:
            continue
        item = {
            "species_code": _first(record, "speciesCode", "species_code"),
            "common_name": _first(record, "comName", "commonName", "vernacularName"),
            "scientific_name": scientific_name,
            "category": _first(record, "category", "taxonRank", "rank"),
            "family": _first(record, "familySciName", "family", "family_scientific_name"),
            "order": _first(record, "order", "orderSciName", "order_scientific_name"),
        }
        sanitized[(scientific_name.casefold(), item["species_code"])] = item
    return [sanitized[key] for key in sorted(sanitized)[:limit]], private_records_excluded


def _sanitize_ebird_observations(
    records: Iterable[Mapping[str, object]], *, limit: int
) -> tuple[list[dict[str, str]], int]:
    sanitized: list[dict[str, str]] = []
    private_records_excluded = 0
    for record in records:
        if _boolean_flag(record, "locationPrivate", "locPrivate"):
            private_records_excluded += 1
            continue
        scientific_name = _first(record, "sciName", "scientificName", "scientific_name")
        if not scientific_name:
            continue
        date = _date_only(_first(record, "obsDt", "eventDate", "observation_date"))
        safe = {
            "species_code": _first(record, "speciesCode", "species_code"),
            "common_name": _first(record, "comName", "commonName", "vernacularName"),
            "scientific_name": scientific_name,
            "observation_date": date,
            "count": _first(record, "howMany", "count", "individualCount"),
            "country_code": _first(record, "countryCode", "country_code"),
            "region_code": _first(record, "subnational1Code", "region_code"),
        }
        safe["record_id"] = _stable_id("ebird_observation", safe)
        sanitized.append(safe)
    sanitized.sort(
        key=lambda item: (
            item["scientific_name"].casefold(),
            item["observation_date"],
            item["record_id"],
        )
    )
    return sanitized[:limit], private_records_excluded


def _sanitize_gbif_occurrences(
    records: Iterable[Mapping[str, object]], *, limit: int
) -> list[dict[str, str]]:
    sanitized: list[dict[str, str]] = []
    for record in records:
        scientific_name = _first(record, "scientificName", "species", "acceptedScientificName")
        if not scientific_name:
            continue
        source_key = _first(record, "key", "gbifID", "occurrenceID", "id")
        date = _date_only(_first(record, "eventDate", "dateIdentified", "year"))
        safe = {
            "scientific_name": scientific_name,
            "accepted_scientific_name": _first(record, "acceptedScientificName"),
            "common_name": _first(record, "vernacularName", "commonName"),
            "taxon_key": _first(record, "taxonKey", "speciesKey"),
            "basis_of_record": _first(record, "basisOfRecord"),
            "event_date": date,
            "country_code": _first(record, "countryCode"),
            "state_province": _first(record, "stateProvince"),
            "license": _first(record, "license"),
            "source_key_fingerprint": _sha256(source_key.encode("utf-8"))[:16]
            if source_key
            else "",
        }
        safe["record_id"] = _stable_id("gbif_occurrence", safe)
        sanitized.append(safe)
    sanitized.sort(
        key=lambda item: (
            item["scientific_name"].casefold(),
            item["event_date"],
            item["record_id"],
        )
    )
    return sanitized[:limit]


def _line(label: str, value: str) -> str:
    return f"- {label}: {value or 'not recorded'}"


def _render_ebird_document(
    taxa: Sequence[Mapping[str, str]], observations: Sequence[Mapping[str, str]]
) -> DocumentRecord:
    lines = [
        "# Bounded eBird observations and taxonomy",
        "",
        "This sanitized fixture excludes people, checklist identifiers, comments, media, and exact coordinates.",
        "",
        "## Taxonomy",
    ]
    for item in taxa:
        lines.extend(
            [
                "",
                f"### {item['scientific_name']}",
                _line("Species code", item["species_code"]),
                _line("Common name", item["common_name"]),
                _line("Category", item["category"]),
                _line("Family", item["family"]),
                _line("Order", item["order"]),
            ]
        )
    lines.extend(["", "## Recorded observations"])
    for item in observations:
        lines.extend(
            [
                "",
                f"### {item['record_id']}",
                _line("Scientific name", item["scientific_name"]),
                _line("Species code", item["species_code"]),
                _line("Common name", item["common_name"]),
                _line("Observation date", item["observation_date"]),
                _line("Count", item["count"]),
                _line("Country code", item["country_code"]),
                _line("Coarse region code", item["region_code"]),
            ]
        )
    return DocumentRecord(
        document_id="databox-ebird-bounded-document",
        title="Databox eBird bounded observations and taxonomy",
        content="\n".join(lines).rstrip() + "\n",
        source_uri="fixture://databox/ebird/bounded-document",
    )


def _render_gbif_relation(records: Sequence[Mapping[str, str]]) -> tuple[DocumentRecord, ...]:
    documents: list[DocumentRecord] = []
    for item in records:
        content = "\n".join(
            [
                "# GBIF occurrence",
                _line("Scientific name", item["scientific_name"]),
                _line("Accepted scientific name", item["accepted_scientific_name"]),
                _line("Common name", item["common_name"]),
                _line("Taxon key", item["taxon_key"]),
                _line("Basis of record", item["basis_of_record"]),
                _line("Event date", item["event_date"]),
                _line("Country code", item["country_code"]),
                _line("State or province", item["state_province"]),
                _line("License", item["license"]),
                _line("Source key fingerprint", item["source_key_fingerprint"]),
            ]
        ) + "\n"
        documents.append(
            DocumentRecord(
                document_id=item["record_id"],
                title=f"GBIF occurrence · {item['scientific_name']}",
                content=content,
                source_uri=f"source-record://databox-gbif/{item['record_id']}",
            )
        )
    return tuple(documents)


def build_databox_pilot_fixture(
    paths: DataboxPilotPaths,
    *,
    max_taxa: int = 12,
    max_ebird_observations: int = 24,
    max_gbif_occurrences: int = 24,
    license_declarations: Mapping[str, str] | None = None,
    privacy_review_status: str = "pending_operator_review",
    license_review_status: str = "pending_operator_review",
    policy_reviewer_id: str | None = None,
    policy_reviewed_at: str | None = None,
) -> DataboxPilotFixture:
    """Build deterministic sanitized derivatives from caller-owned JSON inputs."""

    limits = (max_taxa, max_ebird_observations, max_gbif_occurrences)
    if any(type(value) is not int or value < 1 for value in limits):
        raise ValueError("all pilot limits must be positive integers")
    checkout = paths.checkout.expanduser().resolve(strict=True)
    observations_path = _resolve_input(
        checkout,
        paths.ebird_observations,
        role="ebird_observations",
        provider="ebird",
    )
    taxonomy_path = _resolve_input(
        checkout,
        paths.ebird_taxonomy,
        role="ebird_taxonomy_capture",
        provider="ebird",
    )
    gbif_path = _resolve_input(
        checkout,
        paths.gbif_occurrences,
        role="gbif_occurrences",
        provider="gbif",
    )

    observations_raw, observation_records = _load_records(
        observations_path, preferred_keys=("observations", "results", "data", "records")
    )
    taxonomy_raw, taxonomy_records = _load_records(
        taxonomy_path, preferred_keys=("taxonomy", "taxa", "results", "data", "records")
    )
    gbif_raw, gbif_records = _load_records(
        gbif_path, preferred_keys=("occurrences", "results", "data", "records")
    )
    taxa, private_taxonomy_records_excluded = _sanitize_taxa(
        taxonomy_records, limit=max_taxa
    )
    observations, private_records_excluded = _sanitize_ebird_observations(
        observation_records, limit=max_ebird_observations
    )
    occurrences = _sanitize_gbif_occurrences(gbif_records, limit=max_gbif_occurrences)
    if not taxa or not observations or not occurrences:
        raise ValueError("pilot inputs must yield taxonomy, eBird observations, and GBIF occurrences")
    privacy_review_status = _text(privacy_review_status)
    license_review_status = _text(license_review_status)
    checkout_revision = _text(paths.checkout_revision)
    source_observed_at = _timestamp(
        paths.source_observed_at,
        field_name="source_observed_at",
    )
    if (
        not privacy_review_status
        or not license_review_status
        or not checkout_revision
        or not source_observed_at
    ):
        raise ValueError("checkout revision and review statuses must be non-empty")
    try:
        checkout_revision_verified, checkout_dirty = _checkout_revision_state(
            checkout, checkout_revision
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("could not verify the supplied Databox checkout revision") from exc
    if privacy_review_status not in REVIEW_STATUSES:
        raise ValueError(f"unsupported privacy review status: {privacy_review_status}")
    if license_review_status not in REVIEW_STATUSES:
        raise ValueError(f"unsupported license review status: {license_review_status}")
    reviewer = _text(policy_reviewer_id) or None
    reviewed_at = _timestamp(
        policy_reviewed_at,
        field_name="policy_reviewed_at",
    ) or None
    if APPROVED_LOCAL_REVIEW in {privacy_review_status, license_review_status} and (
        reviewer is None or reviewed_at is None
    ):
        raise ValueError(
            "approved policy review requires policy_reviewer_id and policy_reviewed_at"
        )

    def provenance(path: Path, raw: bytes, count: int) -> InputProvenance:
        return InputProvenance(
            relative_path=path.relative_to(checkout).as_posix(),
            sha256=_sha256(raw),
            byte_count=len(raw),
            record_count=count,
        )

    declarations = {
        "ebird": "UNVERIFIED: operator must supply the applicable eBird terms",
        "gbif": "UNVERIFIED: operator must supply the applicable GBIF license",
    }
    if license_declarations is not None:
        for key in declarations:
            supplied = _text(license_declarations.get(key))
            if supplied:
                declarations[key] = supplied
    if license_review_status == APPROVED_LOCAL_REVIEW and any(
        value.casefold().startswith("unverified") for value in declarations.values()
    ):
        raise ValueError(
            "approved license review requires explicit eBird and GBIF declarations"
        )
    ebird_document = _render_ebird_document(taxa, observations)
    gbif_relation = _render_gbif_relation(occurrences)
    derivative_hashes = {
        "ebird_document": _sha256(_canonical_json(ebird_document.to_dict())),
        "gbif_relation": _sha256(
            _canonical_json([item.to_dict() for item in gbif_relation])
        ),
    }
    derivative_hashes.update(
        {
            f"gbif_row:{item.document_id}": _sha256(_canonical_json(item.to_dict()))
            for item in gbif_relation
        }
    )
    manifest = FixtureManifest(
        schema_version=1,
        transform_version=TRANSFORM_VERSION,
        checkout_revision=checkout_revision,
        checkout_revision_verified=checkout_revision_verified,
        checkout_dirty=checkout_dirty,
        source_observed_at=source_observed_at,
        inputs=tuple(
            sorted(
                {
                    item.relative_path: item
                    for item in (
                        provenance(
                            observations_path,
                            observations_raw,
                            len(observation_records),
                        ),
                        provenance(
                            taxonomy_path,
                            taxonomy_raw,
                            len(taxonomy_records),
                        ),
                        provenance(gbif_path, gbif_raw, len(gbif_records)),
                    )
                }.values(),
                key=lambda item: item.relative_path,
            )
        ),
        input_roles=tuple(
            sorted(
                (
                    ("ebird_observations", observations_path.relative_to(checkout).as_posix()),
                    ("ebird_taxonomy_capture", taxonomy_path.relative_to(checkout).as_posix()),
                    ("gbif_occurrences", gbif_path.relative_to(checkout).as_posix()),
                )
            )
        ),
        derivative_hashes=tuple(sorted(derivative_hashes.items())),
        licenses=tuple(sorted(declarations.items())),
        record_licenses=tuple(
            sorted({item["license"] for item in occurrences if item["license"]})
        ),
        privacy_review_status=privacy_review_status,
        license_review_status=license_review_status,
        policy_reviewer_id=reviewer,
        policy_reviewed_at=reviewed_at,
        privacy_actions=(
            "exclude every record marked as a private-location observation",
            "allow-list fields before rendering",
            "remove people, comments, media, checklist identifiers, and exact coordinates",
            "truncate timestamps to source-recorded dates",
            "replace occurrence source keys with deterministic fingerprints",
            "retain only coarse country and regional geography",
        ),
        excluded_counts=(
            ("ebird_observation_private_location_records", private_records_excluded),
            (
                "ebird_taxonomy_private_location_records",
                private_taxonomy_records_excluded,
            ),
        ),
        limits=(
            ("ebird_observations", max_ebird_observations),
            ("ebird_taxa", max_taxa),
            ("gbif_occurrences", max_gbif_occurrences),
        ),
        selected_counts=(
            ("ebird_observations", len(observations)),
            ("ebird_taxa", len(taxa)),
            ("gbif_occurrences", len(occurrences)),
        ),
    )
    identity = manifest.content_identity_dict()
    fixture = DataboxPilotFixture(
        fixture_id=f"databox_fixture_{_sha256(_canonical_json(identity))}",
        ebird_document=ebird_document,
        gbif_relation=gbif_relation,
        ebird_scientific_names=tuple(
            sorted(
                {item["scientific_name"] for item in taxa}
                | {item["scientific_name"] for item in observations},
                key=str.casefold,
            )
        ),
        gbif_scientific_names=tuple(
            sorted({item["scientific_name"] for item in occurrences}, key=str.casefold)
        ),
        manifest=manifest,
    )
    fixture.verify_identity()
    return fixture


def materialize_fixture(fixture: DataboxPilotFixture, output_dir: Path) -> tuple[Path, ...]:
    """Write only sanitized derivatives to a new or empty explicit directory."""

    fixture.verify_identity()
    target = output_dir.expanduser()
    if target.exists() and any(target.iterdir()):
        raise ValueError("fixture output directory must be absent or empty")
    target.mkdir(parents=True, exist_ok=True)
    manifest_path = target / "manifest.json"
    ebird_path = target / "ebird_document.json"
    gbif_path = target / "gbif_documents.jsonl"
    manifest_payload = {
        "fixture_id": fixture.fixture_id,
        **fixture.manifest.to_dict(),
    }
    manifest_path.write_bytes(_canonical_json(manifest_payload) + b"\n")
    ebird_path.write_bytes(_canonical_json(fixture.ebird_document.to_dict()) + b"\n")
    gbif_path.write_bytes(
        b"".join(_canonical_json(document.to_dict()) + b"\n" for document in fixture.gbif_relation)
    )
    paths = (manifest_path, ebird_path, gbif_path)
    verify_materialized_fixture(fixture, paths)
    return paths


def verify_materialized_fixture(
    fixture: DataboxPilotFixture,
    paths: Sequence[Path],
) -> None:
    """Verify exact sanitized artifact bytes against the in-memory fixture."""

    fixture.verify_identity()
    if len(paths) != 3:
        raise ValueError("fixture verification requires manifest, eBird, and GBIF paths")
    manifest_payload = {
        "fixture_id": fixture.fixture_id,
        **fixture.manifest.to_dict(),
    }
    expected = (
        _canonical_json(manifest_payload) + b"\n",
        _canonical_json(fixture.ebird_document.to_dict()) + b"\n",
        b"".join(
            _canonical_json(document.to_dict()) + b"\n"
            for document in fixture.gbif_relation
        ),
    )
    for path, expected_bytes in zip(paths, expected, strict=True):
        if path.read_bytes() != expected_bytes:
            raise RuntimeError(f"sanitized pilot artifact failed verification: {path.name}")


def materialize_gbif_sqlite(
    fixture: DataboxPilotFixture,
    database_path: Path,
) -> SQLiteMaterialization:
    """Create the durable local relation used by direct SQL retrieval."""

    fixture.verify_identity()
    target = database_path.expanduser()
    if target.exists():
        raise ValueError("SQLite pilot output must not already exist")
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(target) as connection:
        connection.execute(
            """
            CREATE TABLE gbif_documents (
                document_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                source_uri TEXT NOT NULL,
                content_sha256 TEXT NOT NULL
            )
            """
        )
        connection.executemany(
            """
            INSERT INTO gbif_documents(
                document_id, title, content, source_uri, content_sha256
            ) VALUES (?, ?, ?, ?, ?)
            """,
            tuple(
                (
                    item.document_id,
                    item.title,
                    item.content,
                    item.source_uri,
                    _sha256(item.content.encode("utf-8")),
                )
                for item in fixture.gbif_relation
            ),
        )
    verify_gbif_sqlite(fixture, target)
    return SQLiteMaterialization(
        database_path=target.resolve(),
        relation="gbif_documents",
        row_count=len(fixture.gbif_relation),
        logical_hash=dict(fixture.manifest.derivative_hashes)["gbif_relation"],
    )


def verify_gbif_sqlite(fixture: DataboxPilotFixture, database_path: Path) -> None:
    """Verify the exact logical relation and per-row content hashes."""

    fixture.verify_identity()
    target = database_path.expanduser().resolve(strict=True)
    try:
        with sqlite3.connect(f"file:{target}?mode=ro", uri=True) as connection:
            rows = connection.execute(
                """
                SELECT document_id, title, content, source_uri, content_sha256
                FROM gbif_documents ORDER BY document_id
                """
            ).fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError("durable GBIF relation schema could not be verified") from exc
    actual = tuple(
        DocumentRecord(
            document_id=str(row[0]),
            title=str(row[1]),
            content=str(row[2]),
            source_uri=str(row[3]),
        )
        for row in rows
    )
    expected = tuple(sorted(fixture.gbif_relation, key=lambda item: item.document_id))
    if actual != expected:
        raise RuntimeError("durable GBIF relation failed logical verification")
    for row in rows:
        if str(row[4]) != _sha256(str(row[2]).encode("utf-8")):
            raise RuntimeError("durable GBIF relation contains a bad content hash")


class SQLiteGbifRelation:
    """Read-only direct relation adapter used beside the Buoy projection."""

    def __init__(
        self,
        fixture: DataboxPilotFixture,
        database_path: Path | None = None,
    ) -> None:
        self._fixture = fixture
        self._database_path = database_path

    def _documents(self) -> tuple[DocumentRecord, ...]:
        if self._database_path is None:
            with sqlite3.connect(":memory:") as connection:
                connection.execute(
                    "CREATE TABLE gbif_documents(document_id, title, content, source_uri)"
                )
                connection.executemany(
                    "INSERT INTO gbif_documents VALUES (?, ?, ?, ?)",
                    tuple(
                        (
                            item.document_id,
                            item.title,
                            item.content,
                            item.source_uri,
                        )
                        for item in self._fixture.gbif_relation
                    ),
                )
                rows = connection.execute(
                    """
                    SELECT document_id, title, content, source_uri
                    FROM gbif_documents ORDER BY document_id
                    """
                ).fetchall()
        else:
            target = self._database_path.expanduser().resolve(strict=True)
            with sqlite3.connect(f"file:{target}?mode=ro", uri=True) as connection:
                rows = connection.execute(
                    """
                    SELECT document_id, title, content, source_uri
                    FROM gbif_documents ORDER BY document_id
                    """
                ).fetchall()
        return tuple(
            DocumentRecord(
                document_id=str(row[0]),
                title=str(row[1]),
                content=str(row[2]),
                source_uri=str(row[3]),
            )
            for row in rows
        )

    def search(self, query: str, *, top_k: int) -> tuple[SearchHit, ...]:
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        query_tokens = set(_TOKEN.findall(query.casefold()))
        if not query_tokens:
            raise ValueError("query must be non-empty")
        ranked: list[tuple[int, str, DocumentRecord]] = []
        for document in self._documents():
            tokens = set(_TOKEN.findall(f"{document.title} {document.content}".casefold()))
            overlap = len(query_tokens & tokens)
            if overlap:
                ranked.append((-overlap, document.document_id, document))
        ranked.sort(key=lambda item: (item[0], item[1]))
        return tuple(
            SearchHit(
                namespace=DIRECT_GBIF_NAMESPACE,
                row_id=document.document_id,
                title=document.title,
                content=document.content,
                score_info={"direct_sql_lexical_overlap": -negative_overlap},
            )
            for negative_overlap, _document_id, document in ranked[:top_k]
        )


def materialize_gbif_duckdb(
    fixture: DataboxPilotFixture,
    database_path: Path,
) -> DuckDBMaterialization:
    """Materialize the bounded GBIF rows with an optional local DuckDB runtime.

    DuckDB remains an integration dependency supplied by Databox or the caller;
    it is not required for Kite's provider-free unit suite. Existing database
    files are never overwritten.
    """

    target = database_path.expanduser()
    if target.exists():
        raise ValueError("DuckDB pilot output must not already exist")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        import duckdb  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "DuckDB materialization requires a caller-supplied duckdb runtime"
        ) from exc
    rows = tuple(
        (item.document_id, item.title, item.content, item.source_uri)
        for item in fixture.gbif_relation
    )
    logical_hash = _sha256(_canonical_json(rows))
    connection = duckdb.connect(str(target))
    try:
        connection.execute("CREATE SCHEMA corpus")
        connection.execute(
            """
            CREATE TABLE corpus.gbif_documents (
                document_id VARCHAR PRIMARY KEY,
                title VARCHAR NOT NULL,
                content VARCHAR NOT NULL,
                source_uri VARCHAR NOT NULL
            )
            """
        )
        connection.executemany(
            "INSERT INTO corpus.gbif_documents VALUES (?, ?, ?, ?)", rows
        )
        connection.execute(
            """
            CREATE TABLE corpus.fixture_manifest (
                fixture_id VARCHAR PRIMARY KEY,
                logical_hash VARCHAR NOT NULL,
                row_count INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO corpus.fixture_manifest VALUES (?, ?, ?)",
            [fixture.fixture_id, logical_hash, len(rows)],
        )
        persisted = connection.execute(
            """
            SELECT document_id, title, content, source_uri
            FROM corpus.gbif_documents
            ORDER BY document_id
            """
        ).fetchall()
        expected = sorted(rows, key=lambda item: item[0])
        if persisted != expected:
            raise RuntimeError("DuckDB pilot materialization failed logical verification")
    except Exception:
        connection.close()
        target.unlink(missing_ok=True)
        raise
    connection.close()
    return DuckDBMaterialization(
        database_path=target.resolve(),
        relation="corpus.gbif_documents",
        row_count=len(rows),
        logical_hash=logical_hash,
    )


def _fixture_apply_payload(
    *,
    namespace: str,
    region: str,
    source_kind: str,
    source: Mapping[str, object],
    site_id: str,
    artifact_hash: str,
    rows: int,
) -> dict[str, object]:
    return {
        "receipt_schema_version": 1,
        "command": "apply",
        "approved": True,
        "dry_run": False,
        "content_applied": True,
        "state_updated": True,
        "artifact_verified": True,
        "delete_stale": False,
        "namespace": namespace,
        "region": region,
        "source_kind": source_kind,
        "source": dict(source),
        "site_id": site_id,
        "plan_id": f"plan_fixture_{artifact_hash[:16]}",
        "apply_id": f"apply_fixture_{artifact_hash[:16]}",
        "artifact_hash": artifact_hash,
        "embedding_model": FIXTURE_EMBEDDING.model,
        "embedding_precision": FIXTURE_EMBEDDING.precision,
        "vector_dimensions": FIXTURE_EMBEDDING.dimensions,
        "rows_upserted": rows,
        "rows_deleted": 0,
        "stale_rows_retained": 0,
        "ranking": {
            "ranking_mode": "page",
            "ranking_profile": "none",
            "ranking_pool": 20,
            "ranking_aggregation": "max",
        },
    }


def build_ebird_fixture_apply_payload(
    fixture: DataboxPilotFixture,
    *,
    region: str = FIXTURE_REGION,
) -> dict[str, object]:
    """Create the one simulated Buoy payload used by the central rehearsal."""

    ebird_hash = _sha256(_canonical_json(fixture.ebird_document.to_dict()))
    ebird_source_id = f"file-md-databox-ebird-{ebird_hash[:16]}"
    return _fixture_apply_payload(
            namespace=f"{ebird_source_id}-v1",
            region=region,
            source_kind="document",
            source={
                "kind": "local_file",
                "uri": f"file://{ebird_source_id}",
                "title": fixture.ebird_document.title,
                "attributes": {
                    "filename": "databox-ebird-bounded.md",
                    "extension": "md",
                    "sha256": ebird_hash,
                    "source_id": ebird_source_id,
                },
            },
            site_id=ebird_source_id,
            artifact_hash=ebird_hash,
            rows=1,
    )


def build_fixture_apply_payloads(
    fixture: DataboxPilotFixture,
    *,
    region: str = FIXTURE_REGION,
) -> tuple[dict[str, object], dict[str, object]]:
    """Create Buoy contract fixtures for both currently supported source shapes.

    The GBIF payload exists only for isolated Buoy-contract tests. The governed
    vertical slice deliberately builds and records only the eBird payload, then
    queries the GBIF relation directly.
    """

    ebird = build_ebird_fixture_apply_payload(fixture, region=region)
    gbif_hash = _sha256(_canonical_json([item.to_dict() for item in fixture.gbif_relation]))
    gbif = _fixture_apply_payload(
            namespace="duckdb-databox-gbif-bounded-v1",
            region=region,
            source_kind="database",
            source={
                "kind": "duckdb_relation",
                "uri": "duckdb://databox-gbif-bounded",
                "title": "Databox GBIF bounded occurrence documents",
                "attributes": {
                    "database_backend": "duckdb",
                    "database_source_id": "databox-gbif-bounded",
                    "database_relation": "corpus.gbif_documents",
                },
            },
            site_id="duckdb-databox-gbif-bounded",
            artifact_hash=gbif_hash,
            rows=len(fixture.gbif_relation),
    )
    return ebird, gbif


def build_ebird_fixture_receipt(
    fixture: DataboxPilotFixture,
    *,
    connection_id: str = FIXTURE_CONNECTION_ID,
    region: str = FIXTURE_REGION,
) -> IndexReceipt:
    """Validate only the simulated eBird apply used by the central rehearsal."""

    return IndexReceipt.from_buoy_apply(
        build_ebird_fixture_apply_payload(fixture, region=region),
        connection_id=connection_id,
    )


def build_fixture_receipts(
    fixture: DataboxPilotFixture,
    *,
    connection_id: str = FIXTURE_CONNECTION_ID,
    region: str = FIXTURE_REGION,
) -> tuple[IndexReceipt, IndexReceipt]:
    """Validate fixture-only raw payloads through the Buoy schema-v1 contract."""

    return tuple(
        IndexReceipt.from_buoy_apply(payload, connection_id=connection_id)
        for payload in build_fixture_apply_payloads(fixture, region=region)
    )  # type: ignore[return-value]


class FixtureBuoyAdapter:
    """Deterministic lexical fixture adapter; it cannot make provider calls."""

    def __init__(self, fixture: DataboxPilotFixture, receipts: Sequence[IndexReceipt]) -> None:
        if not receipts:
            raise ValueError("the fixture adapter requires at least one explicit receipt")
        self._receipts = {receipt.namespace: receipt for receipt in receipts}
        if len(self._receipts) != len(receipts):
            raise ValueError("fixture receipt namespaces must be unique")
        documents: dict[str, tuple[DocumentRecord, ...]] = {}
        for receipt in receipts:
            source_kind = receipt.source["kind"]
            if source_kind == "local_file":
                documents[receipt.namespace] = (fixture.ebird_document,)
            elif source_kind == "duckdb_relation":
                documents[receipt.namespace] = fixture.gbif_relation
            else:
                raise ValueError(f"unsupported fixture source kind: {source_kind}")
        self._documents = documents

    def inspect(self, namespace: str) -> IndexReceipt:
        try:
            return self._receipts[namespace]
        except KeyError as exc:
            raise KeyError(f"unknown fixture namespace: {namespace}") from exc

    def documents(self, namespace: str) -> tuple[DocumentRecord, ...]:
        try:
            return self._documents[namespace]
        except KeyError as exc:
            raise KeyError(f"unknown fixture namespace: {namespace}") from exc

    def document(self, namespace: str, row_id: str) -> DocumentRecord:
        for document in self.documents(namespace):
            if document.document_id == row_id:
                return document
        raise KeyError(f"unknown fixture row: {(namespace, row_id)}")

    def search(self, namespace: str, query: str, *, top_k: int) -> tuple[SearchHit, ...]:
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        query_tokens = set(_TOKEN.findall(query.casefold()))
        if not query_tokens:
            raise ValueError("query must be non-empty")
        ranked: list[tuple[int, str, DocumentRecord]] = []
        for document in self.documents(namespace):
            tokens = set(_TOKEN.findall(f"{document.title} {document.content}".casefold()))
            overlap = len(query_tokens & tokens)
            if overlap:
                ranked.append((-overlap, document.document_id, document))
        ranked.sort(key=lambda item: (item[0], item[1]))
        return tuple(
            SearchHit(
                namespace=namespace,
                row_id=document.document_id,
                title=document.title,
                content=document.content,
                score_info={"fixture_lexical_overlap": -negative_overlap},
            )
            for negative_overlap, _document_id, document in ranked[:top_k]
        )


def _card_semantic_scores(query: str, cards: Sequence[CorpusCard]) -> dict[str, float]:
    query_tokens = set(_TOKEN.findall(query.casefold()))
    return {
        card.namespace: float(
            len(
                query_tokens
                & set(
                    _TOKEN.findall(
                        f"{card.title} {card.summary} {' '.join(card.aliases)} {' '.join(card.tags)}".casefold()
                    )
                )
            )
        )
        for card in cards
    }


def _pilot_proposals(
    fixture: DataboxPilotFixture,
    *,
    retrieved_row_ids: frozenset[str],
) -> tuple[PilotProposal, ...]:
    """Generate claims only from the exact rows selected by federated retrieval."""

    ebird_names = (
        fixture.ebird_scientific_names
        if fixture.ebird_document.document_id in retrieved_row_ids
        else ()
    )
    retrieved_gbif = tuple(
        document
        for document in fixture.gbif_relation
        if document.document_id in retrieved_row_ids
    )
    ebird = {
        _normalized_scientific_name(name): name
        for name in ebird_names
    }
    gbif = {
        _normalized_scientific_name(name): name
        for document in retrieved_gbif
        for name in (document.title.removeprefix("GBIF occurrence · "),)
    }
    common = sorted(set(ebird) & set(gbif))
    if not common:
        return ()
    ebird_evidence = (fixture.ebird_document.document_id,)
    gbif_evidence = tuple(document.document_id for document in retrieved_gbif)
    shared_gbif_evidence = tuple(
        document.document_id
        for document in retrieved_gbif
        if any(name in document.content.casefold() for name in common)
    )

    def proposal_id(kind: str, name: str) -> str:
        return f"proposal_{_sha256(_canonical_json({'kind': kind, 'name': name}))}"

    species_id = proposal_id("concept", "species")
    observation_id = proposal_id("concept", "ebird_observation")
    occurrence_id = proposal_id("concept", "gbif_occurrence")
    observation_species_id = proposal_id(
        "relationship", "ebird_observation_describes_species"
    )
    occurrence_species_id = proposal_id(
        "relationship", "gbif_occurrence_describes_species"
    )
    business_key_id = proposal_id("business_key", "species_scientific_name")
    ebird_species_mapping = {
        "source_asset_id": "databox-ebird-observations",
        "path": "ebird_document.json#/content",
        "role": "Scientific-name labels in the canonical sanitized document",
    }
    gbif_species_mapping = {
        "source_asset_id": "databox-gbif-occurrences",
        "path": "gbif_documents.content",
        "role": "Scientific-name label in the canonical content column",
    }
    ebird_observation_mapping = {
        "source_asset_id": "databox-ebird-observations",
        "path": "ebird_document.json#/content",
        "role": "Observation blocks in the canonical sanitized document",
    }
    gbif_occurrence_mapping = {
        "source_asset_id": "databox-gbif-occurrences",
        "path": "gbif_documents.document_id",
        "role": "Primary key of the bounded source occurrence grain",
    }
    proposals: list[PilotProposal] = [
        PilotProposal(
            proposal_id=species_id,
            title="Concept · Species",
            summary=(
                "Propose a shared Species concept because both sources explicitly name taxa; "
                "source-native identifiers remain separate until reviewed."
            ),
            kind="concept",
            claim={
                "claim_type": "concept",
                "concept_id": species_id,
                "name": "Species",
                "definition": "A taxonomic species referenced by source observations or occurrences.",
                "source_mappings": [ebird_species_mapping, gbif_species_mapping],
            },
            confidence=0.9,
            evidence=(*ebird_evidence, *shared_gbif_evidence),
            validation_requirements=(
                "Review taxonomy authority and version differences between eBird and GBIF.",
            ),
        ),
        PilotProposal(
            proposal_id=observation_id,
            title="Concept · eBird Observation",
            summary="Keep the recorded eBird observation as its own source concept.",
            kind="concept",
            claim={
                "claim_type": "concept",
                "concept_id": observation_id,
                "name": "eBird Observation",
                "definition": "One source-recorded eBird observation at the bounded source grain.",
                "source_mappings": [ebird_observation_mapping],
            },
            confidence=0.95,
            evidence=ebird_evidence,
        ),
        PilotProposal(
            proposal_id=occurrence_id,
            title="Concept · GBIF Occurrence",
            summary="Keep the GBIF occurrence as its own source concept.",
            kind="concept",
            claim={
                "claim_type": "concept",
                "concept_id": occurrence_id,
                "name": "GBIF Occurrence",
                "definition": "One source-recorded GBIF occurrence at the bounded relation grain.",
                "source_mappings": [gbif_occurrence_mapping],
            },
            confidence=0.95,
            evidence=gbif_evidence,
        ),
        PilotProposal(
            proposal_id=observation_species_id,
            title="Relationship · Observation describes Species",
            summary="An eBird observation records a source-identified bird species.",
            kind="relationship",
            claim={
                "claim_type": "relationship",
                "relationship_id": observation_species_id,
                "name": "eBird Observation describes Species",
                "source_concept_id": observation_id,
                "target_concept_id": species_id,
                "cardinality": "many observations to one source-identified species",
                "source_mappings": [ebird_observation_mapping, ebird_species_mapping],
            },
            confidence=0.9,
            evidence=ebird_evidence,
            dependencies=(observation_id, species_id),
        ),
        PilotProposal(
            proposal_id=occurrence_species_id,
            title="Relationship · Occurrence describes Species",
            summary="A GBIF occurrence records a source-identified bird species.",
            kind="relationship",
            claim={
                "claim_type": "relationship",
                "relationship_id": occurrence_species_id,
                "name": "GBIF Occurrence describes Species",
                "source_concept_id": occurrence_id,
                "target_concept_id": species_id,
                "cardinality": "many occurrences to one source-identified species",
                "source_mappings": [gbif_occurrence_mapping, gbif_species_mapping],
            },
            confidence=0.9,
            evidence=gbif_evidence,
            dependencies=(occurrence_id, species_id),
        ),
        PilotProposal(
            proposal_id=business_key_id,
            title="Business key · Species scientific name",
            summary=(
                "Consider normalized scientific name only as a governed Species-key candidate, "
                "not as proven uniqueness or immutable taxonomic identity."
            ),
            kind="business_key",
            claim={
                "claim_type": "business_key",
                "key_id": business_key_id,
                "concept_id": species_id,
                "expression": "normalized_scientific_name",
                "normalization": "casefold(trim(remove_terminal_authorship(scientific_name)))",
                "scope": "bounded eBird and GBIF source versions only",
                "candidate_only": True,
                "source_mappings": [ebird_species_mapping, gbif_species_mapping],
            },
            confidence=0.65,
            evidence=(*ebird_evidence, *shared_gbif_evidence),
            dependencies=(species_id,),
            validation_requirements=(
                "Profile nulls and collisions across complete source versions.",
                "Resolve synonyms, homonyms, hybrids, rank changes, and authority versions.",
                "Measure stability across more than one acquisition time.",
            ),
        ),
    ]

    def dv_component_proposal(
        *,
        slug: str,
        title: str,
        summary: str,
        component: Mapping[str, object],
        mappings: Sequence[Mapping[str, str]],
        evidence: tuple[str, ...],
        dependencies: tuple[str, ...],
        validation: tuple[str, ...],
    ) -> PilotProposal:
        mapping_id = proposal_id("dv_mapping", slug)
        return PilotProposal(
            proposal_id=mapping_id,
            title=title,
            summary=summary,
            kind="dv_mapping",
            claim={
                "claim_type": "dv_mapping",
                "mapping_id": mapping_id,
                "source_mappings": list(mappings),
                "components": [dict(component)],
            },
            confidence=0.55,
            evidence=evidence,
            dependencies=dependencies,
            validation_requirements=validation,
        )

    proposals.extend(
        (
            dv_component_proposal(
                slug="hub_species_candidate",
                title="Data Vault candidate · Species Hub",
                summary="Review the Species Hub separately from every Link and Satellite.",
                component={
                    "component_id": "hub_species_candidate",
                    "component_type": "hub",
                    "name": "HUB_SPECIES",
                    "business_key_proposal_id": business_key_id,
                },
                mappings=(ebird_species_mapping, gbif_species_mapping),
                evidence=(*ebird_evidence, *shared_gbif_evidence),
                dependencies=(business_key_id,),
                validation=(
                    "Validate business-key uniqueness and stability over multiple loads.",
                    "Retain load timestamp and record source on implementation.",
                ),
            ),
            dv_component_proposal(
                slug="link_ebird_observation_species",
                title="Data Vault candidate · eBird Observation–Species Link",
                summary="Review this source relationship Link independently.",
                component={
                    "component_id": "link_ebird_observation_species",
                    "component_type": "link",
                    "name": "LINK_EBIRD_OBSERVATION_SPECIES",
                    "relationship_proposal_id": observation_species_id,
                },
                mappings=(ebird_observation_mapping, ebird_species_mapping),
                evidence=ebird_evidence,
                dependencies=(observation_species_id,),
                validation=("Confirm source relationship timing and driving keys.",),
            ),
            dv_component_proposal(
                slug="link_gbif_occurrence_species",
                title="Data Vault candidate · GBIF Occurrence–Species Link",
                summary="Review this source relationship Link independently.",
                component={
                    "component_id": "link_gbif_occurrence_species",
                    "component_type": "link",
                    "name": "LINK_GBIF_OCCURRENCE_SPECIES",
                    "relationship_proposal_id": occurrence_species_id,
                },
                mappings=(gbif_occurrence_mapping, gbif_species_mapping),
                evidence=gbif_evidence,
                dependencies=(occurrence_species_id,),
                validation=("Confirm source relationship timing and driving keys.",),
            ),
            dv_component_proposal(
                slug="sat_ebird_observation",
                title="Data Vault candidate · eBird Observation Satellite",
                summary="Review eBird descriptive historization independently of the Species key.",
                component={
                    "component_id": "sat_ebird_observation",
                    "component_type": "satellite",
                    "name": "SAT_EBIRD_OBSERVATION",
                    "parent_concept_id": observation_id,
                },
                mappings=(ebird_observation_mapping,),
                evidence=ebird_evidence,
                dependencies=(observation_id,),
                validation=("Choose parent key and hashdiff after full-source profiling.",),
            ),
            dv_component_proposal(
                slug="sat_gbif_occurrence",
                title="Data Vault candidate · GBIF Occurrence Satellite",
                summary="Review GBIF descriptive historization independently of the Species key.",
                component={
                    "component_id": "sat_gbif_occurrence",
                    "component_type": "satellite",
                    "name": "SAT_GBIF_OCCURRENCE",
                    "parent_concept_id": occurrence_id,
                },
                mappings=(gbif_occurrence_mapping,),
                evidence=gbif_evidence,
                dependencies=(occurrence_id,),
                validation=("Choose parent key and hashdiff after full-source profiling.",),
            ),
        )
    )
    for folded in common:
        name = ebird[folded]
        matching_gbif = tuple(
            document.document_id
            for document in retrieved_gbif
            if folded in document.content.casefold()
        )
        proposals.append(
            PilotProposal(
                proposal_id=proposal_id("taxonomy", folded),
                title=f"Align taxon · {name}",
                summary=(
                    "Propose a reviewable cross-source taxon alignment based on an exact "
                    "normalized scientific-name match; this does not assert that observation records are identical."
                ),
                kind="taxonomy",
                claim={
                    "claim_type": "taxonomy",
                    "alignment_id": proposal_id("taxonomy", folded),
                    "subject_concept_id": species_id,
                    "source_value": name,
                    "target_value": gbif[folded],
                    "match_rule": "exact normalized scientific-name equality",
                    "source_mappings": [ebird_species_mapping, gbif_species_mapping],
                },
                confidence=0.9,
                evidence=(fixture.ebird_document.document_id, *matching_gbif),
                dependencies=(species_id,),
                validation_requirements=(
                    "Confirm accepted-name and synonym status against source taxonomy versions.",
                ),
            )
        )
    return tuple(proposals)


def _workbench_state(
    fixture: DataboxPilotFixture,
    receipts: Sequence[IndexReceipt],
    snapshot: EvidenceSnapshot,
    proposals: Sequence[PilotProposal],
    direct_relation_locator: str,
) -> WorkbenchState:
    sources = (
        WorkbenchSource(
            source_id="databox-ebird-bounded",
            title="Databox eBird bounded observations and taxonomy",
            kind="sanitized document",
            version_id=fixture.fixture_id,
            summary="Caller-owned eBird cassette rendered through a privacy allow-list.",
            durable_locator="fixture://databox/ebird/bounded-document",
            projection_target=" / ".join(
                (receipts[0].connection_id, receipts[0].region, receipts[0].namespace)
            ),
            provenance=tuple(item.sha256 for item in fixture.manifest.inputs if "ebird" in item.relative_path.casefold()),
            coverage="sampled",
            projection_health="fixture_only",
        ),
        WorkbenchSource(
            source_id="databox-gbif-bounded",
            title="Databox GBIF bounded occurrence relation",
            kind="direct SQLite relation",
            version_id=fixture.fixture_id,
            summary="Caller-owned GBIF cassette materialized as deterministic document rows.",
            durable_locator="source-record://databox-gbif/bounded-relation",
            local_binding=direct_relation_locator,
            provenance=tuple(item.sha256 for item in fixture.manifest.inputs if "gbif" in item.relative_path.casefold()),
            coverage="sampled",
            projection_health="not_projected_direct_sql",
        ),
    )
    review = tuple(
        ReviewProposal(
            proposal_id=item.proposal_id,
            title=item.title,
            summary=item.summary,
            kind=item.kind,
            confidence=item.confidence,
            evidence=item.evidence,
            dependencies=item.dependencies,
            validation_requirements=item.validation_requirements,
        )
        for item in proposals
    )
    build = ContextBuild(
        build_id=f"build_{fixture.fixture_id.removeprefix('databox_fixture_')[:16]}",
        title="Databox birds cross-source context rehearsal",
        source_ids=tuple(source.source_id for source in sources),
        status="ready_for_review" if review else "needs_evidence",
        summary="Provider-free evidence freeze over eBird document and GBIF relation fixtures.",
        snapshot_id=snapshot.snapshot_id,
        proposal_count=len(review),
        evidence=tuple(item.row_id for item in snapshot.evidence),
    )
    release = WorkbenchRelease(
        release_id=f"release_{fixture.fixture_id.removeprefix('databox_fixture_')[:16]}",
        title="Databox birds Data Vault guidance candidate",
        status="blocked_on_review",
        summary="Local guidance only; no warehouse, catalog, or provider publication is enabled.",
        build_id=build.build_id,
        validation_status="blocked_on_independent_review",
    )
    return WorkbenchState.create(
        sources=sources, builds=(build,), proposals=review, releases=(release,)
    )


def run_provider_free_rehearsal(
    fixture: DataboxPilotFixture,
    *,
    query: str = "bird observations species taxonomy and GBIF occurrences",
    gbif_relation_path: Path | None = None,
) -> PilotRehearsal:
    """Federate one Buoy projection with one directly queried SQL relation."""

    fixture.require_policy_approval()
    receipts = (build_ebird_fixture_receipt(fixture),)
    cards = (
        CorpusCard(
            receipt=receipts[0],
            title="eBird observations and taxonomy",
            summary="Sanitized recorded bird observations and taxonomy",
            aliases=("eBird", "bird species"),
            tags=("observations", "taxonomy"),
            metadata={"fixture_id": fixture.fixture_id, "fixture_only": "true"},
        ),
    )
    catalog = InMemoryCatalog(cards)
    eligibility = compatible_cards(
        catalog.cards(),
        connection_id=FIXTURE_CONNECTION_ID,
        region=FIXTURE_REGION,
        embedding=FIXTURE_EMBEDDING,
    )
    if len(eligibility.cards) != 1:
        raise RuntimeError(f"fixture cards failed compatibility: {eligibility.exclusions}")
    route = hybrid_route(
        query,
        eligibility.cards,
        semantic_scores=_card_semantic_scores(query, eligibility.cards),
        limit=1,
    )
    adapter = FixtureBuoyAdapter(fixture, receipts)
    projected_groups = tuple(
        (entry.namespace, adapter.search(entry.namespace, query, top_k=5))
        for entry in route
    )
    relation = SQLiteGbifRelation(fixture, gbif_relation_path)
    direct_hits = relation.search(query, top_k=5)
    result_groups = (*projected_groups, (DIRECT_GBIF_NAMESPACE, direct_hits))
    hits = cross_namespace_rrf(result_groups, top_k=10)
    required_namespaces = {receipts[0].namespace, DIRECT_GBIF_NAMESPACE}
    if not hits or {hit.namespace for hit in hits} != required_namespaces:
        raise RuntimeError("the rehearsal query must return evidence from both fixture sources")
    receipt_by_namespace = {receipt.namespace: receipt for receipt in receipts}
    evidence: list[EvidenceRef] = []
    for hit in hits:
        if hit.namespace == DIRECT_GBIF_NAMESPACE:
            document = next(
                item for item in fixture.gbif_relation if item.document_id == hit.row_id
            )
            evidence.append(
                EvidenceRef(
                    row_id=hit.row_id,
                    content_hash=_sha256(document.content.encode("utf-8")),
                    source_uri=document.source_uri,
                )
            )
        else:
            receipt = receipt_by_namespace[hit.namespace]
            document = adapter.document(hit.namespace, hit.row_id)
            evidence.append(
                EvidenceRef(
                    connection_id=receipt.connection_id,
                    region=receipt.region,
                    namespace=receipt.namespace,
                    row_id=hit.row_id,
                    apply_id=receipt.apply_id,
                    artifact_hash=receipt.artifact_hash,
                    content_hash=_sha256(document.content.encode("utf-8")),
                    source_uri=document.source_uri,
                )
            )
    snapshot = EvidenceSnapshot.create(evidence)
    proposals = _pilot_proposals(
        fixture,
        retrieved_row_ids=frozenset(hit.row_id for hit in hits),
    )
    if not proposals:
        raise RuntimeError("the rehearsal requires at least one cross-source taxon proposal")
    direct_locator = (
        "sqlite://:memory:/gbif_documents"
        if gbif_relation_path is None
        else f"{gbif_relation_path.resolve().as_uri()}#table=gbif_documents"
    )
    workbench = _workbench_state(
        fixture,
        receipts,
        snapshot,
        proposals,
        direct_locator,
    )
    return PilotRehearsal(
        fixture=fixture,
        receipts=receipts,
        cards=cards,
        route=route,
        hits=hits,
        snapshot=snapshot,
        proposals=proposals,
        workbench=workbench,
        direct_relation_locator=direct_locator,
        retrieval_modes=("buoy_fixture_projection", "direct_sql_relation"),
    )
