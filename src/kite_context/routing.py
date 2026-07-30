"""Deterministic hybrid routing across validated corpus cards."""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Mapping, Sequence

from kite_context.models import ContractError, CorpusCard

RRF_K = 60
MAX_ROUTE_LIMIT = 10
_TOKEN = re.compile(r"[a-z0-9]+")


def canonical_text(value: str) -> str:
    return " ".join(_TOKEN.findall(value.casefold()))


@dataclass(frozen=True)
class RouteEntry:
    namespace: str
    route_rank: int
    lexical_rank: int | None
    semantic_rank: int
    semantic_score: float
    hybrid_score: float

    def to_dict(self) -> dict[str, object]:
        return {
            "namespace": self.namespace,
            "route_rank": self.route_rank,
            "lexical_rank": self.lexical_rank,
            "semantic_rank": self.semantic_rank,
            "semantic_score": self.semantic_score,
            "hybrid_score": self.hybrid_score,
        }


def lexical_route(
    query: str, cards: Sequence[CorpusCard]
) -> list[tuple[CorpusCard, int, int]]:
    normalized = canonical_text(query)
    padded = f" {normalized} "
    matches: list[tuple[CorpusCard, int, int]] = []
    for card in cards:
        descriptors = {
            descriptor
            for raw in card.descriptors
            if (descriptor := canonical_text(raw))
        }
        selected = {descriptor for descriptor in descriptors if f" {descriptor} " in padded}
        if selected:
            matches.append(
                (card, len(selected), sum(len(item.split()) for item in selected))
            )
    matches.sort(key=lambda item: (-item[1], -item[2], item[0].namespace))
    return matches


def hybrid_route(
    query: str,
    cards: Sequence[CorpusCard],
    *,
    semantic_scores: Mapping[str, float],
    limit: int = 3,
) -> tuple[RouteEntry, ...]:
    """Fuse lexical phrase matches with externally computed semantic scores."""

    if not query.strip():
        raise ContractError("query must be non-empty")
    if limit < 1 or limit > MAX_ROUTE_LIMIT:
        raise ContractError(f"limit must be between 1 and {MAX_ROUTE_LIMIT}")
    namespaces = {card.namespace for card in cards}
    if len(namespaces) != len(cards):
        raise ContractError("eligible cards must have unique namespaces")
    connections = {(card.receipt.connection_id, card.receipt.region) for card in cards}
    if len(connections) > 1:
        raise ContractError("one route cannot cross provider connections or regions")
    if set(semantic_scores) != namespaces:
        raise ContractError("semantic scores must name every eligible namespace exactly once")
    if any(not math.isfinite(float(score)) for score in semantic_scores.values()):
        raise ContractError("semantic scores must be finite")

    lexical = lexical_route(query, cards)
    lexical_rank = {
        card.namespace: rank for rank, (card, _count, _tokens) in enumerate(lexical, 1)
    }
    semantic = sorted(
        ((card.namespace, float(semantic_scores[card.namespace])) for card in cards),
        key=lambda item: (-item[1], item[0]),
    )
    semantic_rank = {
        namespace: (rank, score)
        for rank, (namespace, score) in enumerate(semantic, 1)
    }
    fused: list[tuple[str, float]] = []
    for namespace in sorted(namespaces):
        score = 1.0 / (RRF_K + semantic_rank[namespace][0])
        if namespace in lexical_rank:
            score += 1.0 / (RRF_K + lexical_rank[namespace])
        fused.append((namespace, score))
    fused.sort(key=lambda item: (-item[1], item[0]))

    entries: list[RouteEntry] = []
    for rank, (namespace, score) in enumerate(fused[:limit], 1):
        sem_rank, sem_score = semantic_rank[namespace]
        entries.append(
            RouteEntry(
                namespace=namespace,
                route_rank=rank,
                lexical_rank=lexical_rank.get(namespace),
                semantic_rank=sem_rank,
                semantic_score=sem_score,
                hybrid_score=score,
            )
        )
    return tuple(entries)
