"""Ports that keep durable data, search indexes, and context proposals separate."""

from __future__ import annotations

from typing import Iterable, Protocol

from dataclasses import dataclass

from kite_context.evidence import Assertion, EvidenceSnapshot
from kite_context.federated import SearchHit
from kite_context.models import CorpusCard, IndexReceipt


class BuoyIndexer(Protocol):
    def inspect(self, namespace: str) -> IndexReceipt: ...

    def search(self, namespace: str, query: str, *, top_k: int) -> tuple[SearchHit, ...]: ...


@dataclass(frozen=True)
class ActorContext:
    actor_id: str
    groups: tuple[str, ...] = ()


class CatalogAuthorizer(Protocol):
    """Mandatory policy gate for any future live routing implementation."""

    def may_search(self, actor: ActorContext, card: CorpusCard) -> bool: ...


class EvidenceRepository(Protocol):
    def save_snapshot(self, snapshot: EvidenceSnapshot) -> None: ...

    def save_assertions(self, assertions: Iterable[Assertion]) -> None: ...


@dataclass(frozen=True)
class AcceptedAssertion:
    assertion: Assertion

    def __post_init__(self) -> None:
        if self.assertion.status != "accepted":
            raise ValueError("only accepted assertions may cross the publication boundary")


class ApprovedModelPublisher(Protocol):
    """Publishes reviewed outcomes to a warehouse/dbt/Data Vault control plane."""

    def publish(self, assertions: Iterable[AcceptedAssertion]) -> str: ...
