"""Namespace-qualified fusion over independent Buoy search results."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Mapping, Sequence

RRF_K = 60


@dataclass(frozen=True)
class SearchHit:
    namespace: str
    row_id: str
    title: str = ""
    content: str = ""
    score_info: Mapping[str, object] = field(default_factory=dict)


def cross_namespace_rrf(
    results: Sequence[tuple[str, Sequence[SearchHit]]],
    *,
    top_k: int,
    rrf_k: int = RRF_K,
) -> tuple[SearchHit, ...]:
    """Fuse local ranks without comparing scores from different indexes."""

    if type(top_k) is not int or top_k < 1:
        raise ValueError("top_k must be positive")
    if type(rrf_k) is not int or rrf_k < 0:
        raise ValueError("rrf_k must be a non-negative integer")
    ranked: list[tuple[float, int, int, str, SearchHit]] = []
    seen_namespaces: set[str] = set()
    seen_hits: set[tuple[str, str]] = set()
    for namespace_index, (namespace, hits) in enumerate(results):
        if namespace in seen_namespaces:
            raise ValueError(f"duplicate namespace result group: {namespace!r}")
        seen_namespaces.add(namespace)
        for source_rank, hit in enumerate(hits, 1):
            if hit.namespace != namespace:
                raise ValueError("hit namespace does not match its result group")
            identity = (namespace, hit.row_id)
            if identity in seen_hits:
                raise ValueError(f"duplicate namespace-qualified hit: {identity!r}")
            seen_hits.add(identity)
            score = 1.0 / (rrf_k + source_rank)
            fused = replace(
                hit,
                score_info={
                    **hit.score_info,
                    "cross_namespace_fusion": "rrf",
                    "cross_namespace_rrf_score": score,
                    "namespace_rank": source_rank,
                },
            )
            ranked.append((-score, namespace_index, source_rank, hit.row_id, fused))
    ranked.sort(key=lambda item: item[:4])
    return tuple(item[4] for item in ranked[:top_k])
