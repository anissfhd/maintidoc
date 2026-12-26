"""Calibre le contrôle de soutien : la page citée appuie-t-elle vraiment la phrase ?

Phrases : réponses de référence ViDoRe, en anglais comme le brouillon du modèle. Bonnes pages : celles que les annotateurs ont
retenues. Mauvaises pages : d'autres pages du MÊME manuel, le cas difficile.
"""

from __future__ import annotations

import random

import numpy as np

from maintidoc.agent.citations import sentences
from maintidoc.config import Settings
from maintidoc.evaluation.dataset import load_questions
from maintidoc.retrieval.models import ModelHub
from maintidoc.retrieval.store import VectorStore, access_filter


def collect(settings: Settings, split: str, limit: int) -> tuple[np.ndarray, np.ndarray]:
    picker = random.Random(3)  # noqa: S311
    vectors, reranker = VectorStore(settings), ModelHub(settings.models_dir, settings.onnx_threads).reranker
    everything = access_filter(["public", "interne", "restreint"])
    questions = [q for q in load_questions(settings.raw_dir, split) if q.english_answer]
    picker.shuffle(questions)
    good, bad = [], []

    def passages(doc: str, pages: list[int]) -> list[str]:
        return [r.payload["text"] for p in pages for r in vectors.page_chunks(doc, p, everything, 4)]

    for question in questions[:limit]:
        (doc, _), _ = max(question.relevant.items(), key=lambda item: item[1])
        grades = {p: g for (d, p), g in question.relevant.items() if d == doc}
        right = passages(doc, sorted(grades, key=lambda p: -grades[p])[:2])
        others = [p for p in range(8, 400) if p not in grades]
        wrong: list[str] = []
        for page in picker.sample(others, 60):
            if len(wrong) >= max(2, len(right)):
                break
            wrong += passages(doc, [page])
        claims = [s for s in sentences(question.english_answer) if len(s) > 40][:2]
        if right and wrong:
            for claim in claims:
                good.append(reranker.scores(claim, right).max())
                bad.append(reranker.scores(claim, wrong).max())
    vectors.close()
    return np.array(good), np.array(bad)


def evaluate_support(settings: Settings, limit: int) -> dict[str, object]:
    """Compare des seuils sur l'entraînement, puis mesure le seuil en service sur les manuels de test."""
    good, bad = collect(settings, "train", limit)
    table = [
        {"seuil": t, "gardees": round(float((good >= t).mean()), 3), "rejetees": round(float((bad < t).mean()), 3)}
        for t in (0.003, 0.01, 0.03, 0.05, 0.1, 0.2, 0.4)
    ]
    good_test, bad_test = collect(settings, "test", limit)
    threshold = settings.min_support_score
    return {
        "phrases": len(good_test), "seuil": threshold, "choix_sur_entrainement": table,
        "auc_test": round(float((good_test[:, None] > bad_test[None]).mean()), 3),
        "phrases_exactes_gardees": round(float((good_test >= threshold).mean()), 3),
        "mauvaises_pages_rejetees": round(float((bad_test < threshold).mean()), 3),
    }  # fmt: skip
