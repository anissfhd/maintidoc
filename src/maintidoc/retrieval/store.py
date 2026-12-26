"""Stockage vectoriel Qdrant : un index textuel (dense + creux) et un index visuel séparés."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Sequence
from typing import Any

import numpy as np
from qdrant_client import QdrantClient
from qdrant_client import models as q

from maintidoc.config import Settings
from maintidoc.retrieval import sparse

TEXT = "maintidoc_texte"
VISUAL = "maintidoc_visuel"
_NAMESPACE = uuid.UUID("6f0c1f0e-6d61-4f1c-9a43-6d61696e7469")


def point_id(*parts: Any) -> str:
    """Identifiant stable : réindexer un document remplace ses points au lieu de les dupliquer."""
    return str(uuid.uuid5(_NAMESPACE, "|".join(map(str, parts))))


def access_filter(classifications: Sequence[str], doc_ids: Sequence[str] | None = None) -> q.Filter:
    """Filtre appliqué DANS la recherche : un passage interdit n'atteint jamais l'agent."""
    must = [q.FieldCondition(key="classification", match=q.MatchAny(any=list(classifications)))]
    if doc_ids:
        must.append(q.FieldCondition(key="doc_id", match=q.MatchAny(any=list(doc_ids))))
    return q.Filter(must=must)


class VectorStore:
    def __init__(self, settings: Settings):
        self.embedded = not settings.qdrant_url
        if self.embedded:
            path = settings.data_dir / "qdrant"
            path.mkdir(parents=True, exist_ok=True)
            self.client = QdrantClient(path=str(path), force_disable_check_same_thread=True)
        else:
            key = settings.qdrant_api_key.get_secret_value() or None
            self.client = QdrantClient(url=settings.qdrant_url, api_key=key, timeout=60)
        self._lock = threading.RLock()  # le moteur embarqué n'accepte pas les accès simultanés
        self.ensure()

    def ensure(self) -> None:
        cosine = q.Distance.COSINE
        if not self.client.collection_exists(TEXT):
            self.client.create_collection(
                TEXT,
                vectors_config={"dense": q.VectorParams(size=384, distance=cosine)},
                sparse_vectors_config={"bm25": q.SparseVectorParams(modifier=q.Modifier.IDF)},
            )
        if not self.client.collection_exists(VISUAL):
            self.client.create_collection(
                VISUAL, vectors_config={"clip": q.VectorParams(size=512, distance=cosine)}
            )
        if not self.embedded:
            for name in (TEXT, VISUAL):
                for key in ("doc_id", "classification"):
                    self.client.create_payload_index(name, key, q.PayloadSchemaType.KEYWORD)

    def close(self) -> None:
        self.client.close()

    # --- Écriture ---------------------------------------------------------------
    def add_text(self, payloads: list[dict[str, Any]], vectors: np.ndarray) -> None:
        points = []
        for payload, vector in zip(payloads, vectors, strict=True):
            indices, values = sparse.document_vector(f"{payload['section']}\n{payload['text']}")
            points.append(
                q.PointStruct(
                    id=point_id("t", payload["doc_id"], payload["page"], payload["position"]),
                    vector={"dense": vector.tolist(), "bm25": q.SparseVector(indices=indices, values=values)},
                    payload=payload,
                )
            )
        self._upsert(TEXT, points)

    def add_figures(self, payloads: list[dict[str, Any]], vectors: np.ndarray) -> None:
        points = [
            q.PointStruct(
                id=point_id("v", p["doc_id"], p["page"], p["position"]), vector={"clip": v.tolist()}, payload=p
            )
            for p, v in zip(payloads, vectors, strict=True)
        ]
        self._upsert(VISUAL, points)

    def _upsert(self, collection: str, points: list[q.PointStruct]) -> None:
        with self._lock:
            for start in range(0, len(points), 128):
                self.client.upsert(collection, points[start : start + 128], wait=True)

    def delete_document(self, doc_id: str) -> None:
        selector = q.Filter(must=[q.FieldCondition(key="doc_id", match=q.MatchValue(value=doc_id))])
        with self._lock:
            for name in (TEXT, VISUAL):
                self.client.delete(name, points_selector=q.FilterSelector(filter=selector), wait=True)

    def set_classification(self, doc_id: str, classification: str) -> None:
        selector = q.Filter(must=[q.FieldCondition(key="doc_id", match=q.MatchValue(value=doc_id))])
        with self._lock:
            for name in (TEXT, VISUAL):
                self.client.set_payload(name, {"classification": classification}, points=selector, wait=True)

    # --- Lecture ----------------------------------------------------------------
    def _query(self, collection: str, vector, using: str, flt: q.Filter, limit: int) -> list[q.ScoredPoint]:
        with self._lock:
            return self.client.query_points(
                collection, query=vector, using=using, query_filter=flt, limit=limit, with_payload=True
            ).points

    def search_dense(self, vector: np.ndarray, flt: q.Filter, limit: int) -> list[q.ScoredPoint]:
        return self._query(TEXT, vector.tolist(), "dense", flt, limit)

    def search_sparse(self, text: str, flt: q.Filter, limit: int) -> list[q.ScoredPoint]:
        indices, values = sparse.query_vector(text)
        if not indices:
            return []
        return self._query(TEXT, q.SparseVector(indices=indices, values=values), "bm25", flt, limit)

    def search_visual(self, vector: np.ndarray, flt: q.Filter, limit: int) -> list[q.ScoredPoint]:
        return self._query(VISUAL, vector.tolist(), "clip", flt, limit)

    def page_chunks(self, doc_id: str, page: int, flt: q.Filter, limit: int = 6) -> list[q.Record]:
        must = [*flt.must, q.FieldCondition(key="doc_id", match=q.MatchValue(value=doc_id)),
                q.FieldCondition(key="page", match=q.MatchValue(value=page))]  # fmt: skip
        with self._lock:
            return self.client.scroll(TEXT, scroll_filter=q.Filter(must=must), limit=limit, with_payload=True)[0]

    def count(self) -> dict[str, int]:
        with self._lock:
            return {
                "passages": self.client.count(TEXT, exact=True).count,
                "figures": self.client.count(VISUAL, exact=True).count,
            }
