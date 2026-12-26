"""Ingestion d'un manuel : extraction, plongements, index et provenance.

L'opération est rejouable : un fichier inchangé est ignoré, un fichier modifié remplace l'ancienne version.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from maintidoc.config import Settings
from maintidoc.ingest.pdf import read_pdf
from maintidoc.retrieval.models import ModelHub, sha256_file
from maintidoc.retrieval.store import VectorStore
from maintidoc.security.guard import sanitise_passage
from maintidoc.store import AppStore


@dataclass
class Report:
    doc_id: str
    skipped: bool = False
    pages: int = 0
    passages: int = 0
    figures: int = 0
    ocr_pages: int = 0
    suspicious: int = 0
    seconds: float = 0.0


def ingest_pdf(
    path: Path, *, doc_id: str, title: str, classification: str, source: str, licence: str,
    settings: Settings, store: AppStore, vectors: VectorStore, models: ModelHub, force: bool = False,
) -> Report:  # fmt: skip
    started, digest = time.perf_counter(), sha256_file(path)
    known = store.document(doc_id)
    if known and known["sha256"] == digest and not force:
        if known["classification"] != classification:
            store.set_classification(doc_id, classification)
            vectors.set_classification(doc_id, classification)
        return Report(doc_id, True, known["pages"], known["passages"], known["figures"], known["ocr_pages"])

    report = Report(doc_id)
    provenance: dict[str, Any] = {
        "doc_id": doc_id, "title": title, "classification": classification, "source": source, "sha256": digest,
    }  # fmt: skip
    texts: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    images = []
    folder = settings.figures_dir / doc_id
    folder.mkdir(parents=True, exist_ok=True)
    for page in read_pdf(path):
        report.pages += 1
        report.ocr_pages += page.ocr
        for position, chunk in enumerate(page.chunks):
            clean, found = sanitise_passage(chunk.text)
            report.suspicious += bool(found)
            texts.append({**provenance, "page": page.number, "position": position, "kind": chunk.kind,
                          "section": chunk.section, "text": clean})  # fmt: skip
        for position, figure in enumerate(page.figures):
            name = f"p{page.number:04d}_{position}.jpg"
            image = figure.image
            image.thumbnail((1100, 1100))
            image.save(folder / name, quality=78)
            small = image.copy()
            small.thumbnail((448, 448))
            images.append(small)
            figures.append({**provenance, "page": page.number, "position": position, "caption": figure.caption,
                            "file": f"{doc_id}/{name}"})  # fmt: skip

    vectors.delete_document(doc_id)
    if texts:
        embeddings = models.text.passages([f"{title}\n{t['section']}\n{t['text']}" for t in texts])
        vectors.add_text(texts, embeddings)
    if figures:
        vectors.add_figures(figures, models.clip_image.embed(images))
    report.passages, report.figures = len(texts), len(figures)
    report.seconds = round(time.perf_counter() - started, 1)
    store.save_document(
        id=doc_id, title=title, classification=classification, path=path.as_posix(), sha256=digest, pages=report.pages,
        passages=len(texts), figures=len(figures), ocr_pages=report.ocr_pages, source=source, licence=licence,
    )  # fmt: skip
    return report
