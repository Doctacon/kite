"""Provider-neutral corpus catalog boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol

from kite_context.models import (
    ContractError,
    CorpusCard,
    EmbeddingContract,
    IndexLocator,
    IndexReceipt,
)

KITE_CATALOG_NAMESPACE = "kite-source-index-catalog-v1"
LEGACY_BUOY_CATALOG_NAMESPACE = "buoy-routing-catalog-v1"


class Catalog(Protocol):
    def cards(self) -> tuple[CorpusCard, ...]: ...

    def register_receipt(self, receipt: IndexReceipt) -> None: ...

    def activate(self, card: CorpusCard) -> None: ...

    def history(self, locator: IndexLocator) -> tuple[IndexReceipt, ...]: ...


class InMemoryCatalog:
    """Small deterministic catalog for tests and local design work."""

    def __init__(self, cards: Iterable[CorpusCard] = ()) -> None:
        self._history: dict[IndexLocator, list[IndexReceipt]] = {}
        self._active: dict[IndexLocator, CorpusCard] = {}
        for card in cards:
            self.register_receipt(card.receipt)
            self.activate(card)

    def cards(self) -> tuple[CorpusCard, ...]:
        return tuple(self._active[key] for key in sorted(self._active))

    def register_receipt(self, receipt: IndexReceipt) -> None:
        history = self._history.setdefault(receipt.locator, [])
        matching = [
            existing
            for existing in history
            if existing.apply_id == receipt.apply_id
        ]
        if matching:
            if matching[0] != receipt:
                raise ContractError(
                    "an apply_id cannot be registered with different receipt data"
                )
            return
        history.append(receipt)

    def activate(self, card: CorpusCard) -> None:
        if card.receipt not in self._history.get(card.locator, ()):
            raise ContractError("a receipt must be registered before card activation")
        self._active[card.locator] = card

    def history(self, locator: IndexLocator) -> tuple[IndexReceipt, ...]:
        return tuple(self._history.get(locator, ()))


@dataclass(frozen=True)
class Eligibility:
    cards: tuple[CorpusCard, ...]
    exclusions: dict[str, int]


def compatible_cards(
    cards: Iterable[CorpusCard],
    *,
    connection_id: str,
    region: str,
    embedding: EmbeddingContract,
) -> Eligibility:
    """Apply hard compatibility gates before relevance scoring."""

    if embedding.dimensions is None:
        raise ContractError("routing compatibility requires explicit vector dimensions")
    accepted: list[CorpusCard] = []
    excluded: dict[str, int] = {}
    for card in cards:
        reason: str | None = None
        if not card.enabled:
            reason = "disabled"
        elif card.receipt.connection_id != connection_id:
            reason = "connection"
        elif card.receipt.region != region:
            reason = "region"
        elif card.receipt.embedding.model != embedding.model:
            reason = "embedding_model"
        elif card.receipt.embedding.precision != embedding.precision:
            reason = "embedding_precision"
        elif card.receipt.embedding.dimensions != embedding.dimensions:
            reason = "vector_dimensions"
        if reason is None:
            accepted.append(card)
        else:
            excluded[reason] = excluded.get(reason, 0) + 1
    return Eligibility(cards=tuple(accepted), exclusions=excluded)
