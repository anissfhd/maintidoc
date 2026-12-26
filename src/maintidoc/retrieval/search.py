"""Recherche hybride : dense + BM25 + visuelle, fusion RRF, reranker et sélection des preuves."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
from PIL import Image

from maintidoc.config import Settings
from maintidoc.retrieval import sparse
from maintidoc.retrieval.models import ModelHub
from maintidoc.retrieval.store import VectorStore, access_filter

RRF_K = 60
# Avec un poids de 1, le texte écrasait la photo : 7,5 % de bonnes pages dans les cinq premières, contre 75 % ici
# (40 figures réservées au réglage). Au-delà, plus aucun passage trouvé par le texte ne peut apparaître.
PHOTO_WEIGHT = 4.0


@dataclass
class Evidence:
    number: int
    doc_id: str
    title: str
    page: int
    kind: str
    section: str
    text: str
    score: float
    rerank: float | None
    channels: list[str]
    figures: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SearchResult:
    evidence: list[Evidence]
    confidence: float
    seconds: float
    candidates: int
    ranking: list[tuple[str, int]] = field(default_factory=list)  # pages classées, pour l'évaluation


@dataclass(frozen=True)
class Channels:
    """Canaux activés ; l'évaluation les coupe un par un pour mesurer leur apport."""

    dense: bool = True
    sparse: bool = True
    visual: bool = True
    rerank: bool = True


@dataclass
class _Candidate:
    payload: dict[str, Any]
    fused: float = 0.0
    channels: set[str] = field(default_factory=set)
    rerank: float | None = None

    @property
    def page(self) -> tuple[str, int]:
        return self.payload["doc_id"], self.payload["page"]


def rrf(rank: int, weight: float = 1.0) -> float:
    return weight / (RRF_K + rank)


def _too_similar(a: set[str], b: set[str]) -> bool:
    return bool(a and b) and len(a & b) / min(len(a), len(b)) > 0.85


class SearchEngine:
    def __init__(self, settings: Settings, vectors: VectorStore, models: ModelHub):
        self.settings, self.vectors, self.models = settings, vectors, models

    def search(
        self,
        queries: str | Sequence[str],
        classifications: Sequence[str],
        *,
        image: Image.Image | None = None,
        doc_ids: Sequence[str] | None = None,
        channels: Channels = Channels(),
        limit: int | None = None,
    ) -> SearchResult:
        """La première requête est la question ; les suivantes, ses reformulations."""
        started = time.perf_counter()
        queries = [queries] if isinstance(queries, str) else [q for q in queries if q.strip()]
        limit = limit or self.settings.top_evidence
        flt = access_filter(classifications, doc_ids)
        pool: dict[str, _Candidate] = {}

        def add(points, channel: str, weight: float) -> None:
            for rank, point in enumerate(points, 1):
                candidate = pool.setdefault(str(point.id), _Candidate(point.payload))
                candidate.fused += rrf(rank, weight)
                candidate.channels.add(channel)

        if channels.dense and queries:
            for vector in self.models.text.queries(queries):
                add(self.vectors.search_dense(vector, flt, 40), "dense", 1.0 / len(queries))
        if channels.sparse:
            for query in queries:
                add(self.vectors.search_sparse(query, flt, 40), "lexical", 1.0 / len(queries))

        figures: dict[tuple[str, int], list[dict[str, str]]] = {}
        if channels.visual:
            self._add_visual(queries, image, flt, pool, figures)

        ranked = sorted(pool.values(), key=lambda c: -c.fused)
        head = ranked[: self.settings.top_candidates]
        if channels.rerank and head and queries:
            self._rerank(queries, head, vote=image is not None)
            head.sort(key=lambda c: -c.fused)
        ranked = head + ranked[len(head) :]

        pages = list(dict.fromkeys(c.page for c in ranked))
        chosen = self._select(ranked, limit)
        evidence = [
            Evidence(
                number=i, doc_id=c.payload["doc_id"], title=c.payload["title"], page=c.payload["page"],
                kind=c.payload["kind"], section=c.payload["section"], text=c.payload["text"],
                score=round(c.fused, 5), rerank=None if c.rerank is None else round(c.rerank, 4),
                channels=sorted(c.channels), figures=figures.get(c.page, []),
            )
            for i, c in enumerate(chosen, 1)
        ]  # fmt: skip
        confidence = max((c.rerank or 0.0 for c in head), default=0.0)
        return SearchResult(evidence, confidence, round(time.perf_counter() - started, 2), len(pool), pages)

    def _add_visual(self, queries, image, flt, pool, figures) -> None:
        """Une figure pertinente fait remonter les passages de sa page."""
        vectors: list[tuple[np.ndarray, float]] = []
        if image is not None:
            vectors.append((self.models.clip_image.embed([image])[0], PHOTO_WEIGHT))
        elif queries:
            vectors.append((self.models.clip_text.embed([queries[-1]])[0], 0.35))
        for vector, weight in vectors:
            points = self.vectors.search_visual(vector, flt, 12)
            for rank, point in enumerate(points, 1):
                page = (point.payload["doc_id"], point.payload["page"])
                figures.setdefault(page, []).append(
                    {"file": point.payload["file"], "caption": point.payload["caption"]}
                )
                on_page = [c for c in pool.values() if c.page == page]
                if not on_page and image is not None:
                    for record in self.vectors.page_chunks(*page, flt, limit=2):
                        on_page.append(pool.setdefault(str(record.id), _Candidate(record.payload)))
                for candidate in on_page:
                    candidate.fused += rrf(rank, weight)
                    candidate.channels.add("visuel")

    def _rerank(self, queries: list[str], head: list[_Candidate], vote: bool) -> None:
        passages = [f"{c.payload['title']}. {c.payload['section']}\n{c.payload['text']}" for c in head]
        scores = np.max([self.models.reranker.scores(q, passages) for q in queries[:2]], axis=0)
        for candidate, score in zip(head, scores, strict=True):
            candidate.rerank = float(score)
            candidate.channels.add("reranker")
        # Texte seul : l'ordre du reranker est le meilleur mesuré sur l'entraînement (MRR@10 de 0,571 contre
        # 0,519 en vote). Avec une photo, il ne voit pas l'image : il vote avec la fusion.
        for rank, index in enumerate(np.argsort(-scores), 1):
            head[index].fused = head[index].fused + rrf(rank, 2.0) if vote else 1.0 + float(scores[index])

    @staticmethod
    def _select(ranked: list[_Candidate], limit: int) -> list[_Candidate]:
        """Au plus deux passages par page et aucun quasi-doublon (les listes de contrôle se répètent)."""
        chosen: list[_Candidate] = []
        words: list[set[str]] = []
        for candidate in ranked:
            same_page = sum(c.page == candidate.page for c in chosen)
            bag = set(sparse.tokens(candidate.payload["text"]))
            if same_page >= 2 or any(_too_similar(bag, other) for other in words):
                continue
            chosen.append(candidate)
            words.append(bag)
            if len(chosen) == limit:
                break
        return chosen
