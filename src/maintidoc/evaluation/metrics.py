"""Métriques de recherche, calculées au niveau de la page (granularité des annotations ViDoRe)."""

from __future__ import annotations

import math
from collections.abc import Hashable, Sequence


def recall_at(ranking: Sequence[Hashable], relevant: dict[Hashable, int], k: int) -> float:
    return len(set(ranking[:k]) & relevant.keys()) / len(relevant)


def ndcg_at(ranking: Sequence[Hashable], relevant: dict[Hashable, int], k: int) -> float:
    gain = sum((2 ** relevant.get(page, 0) - 1) / math.log2(i + 2) for i, page in enumerate(ranking[:k]))
    ideal = sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(sorted(relevant.values(), reverse=True)[:k]))
    return gain / ideal


def mrr_at(ranking: Sequence[Hashable], relevant: dict[Hashable, int], k: int) -> float:
    return next((1 / (i + 1) for i, page in enumerate(ranking[:k]) if page in relevant), 0.0)
