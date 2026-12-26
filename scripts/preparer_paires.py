"""Prépare le jeu d'entraînement JSONL du reranker, à partir des annotations humaines de ViDoRe.

Une ligne = une question, un passage pertinent et des passages trompeurs :
  - pertinent : le passage le plus proche de la question sur une page jugée pertinente ;
  - trompeurs : des passages bien classés par la recherche, mais sur des pages non pertinentes.
Seuls les manuels d'entraînement sont utilisés. Les questions de validation sont séparées ici.
"""

from __future__ import annotations

import json

import numpy as np
from qdrant_client import models as q

from maintidoc.config import get_settings
from maintidoc.evaluation.corpus import MANUALS
from maintidoc.evaluation.dataset import TEST_MANUALS, load_questions
from maintidoc.evaluation.run import EVERYTHING, translate_all
from maintidoc.retrieval.models import ModelHub
from maintidoc.retrieval.search import Channels, SearchEngine
from maintidoc.retrieval.store import TEXT, VectorStore, access_filter

NEGATIVES = 5


def as_passage(payload: dict) -> str:
    """Même format que dans SearchEngine._rerank : l'entraînement voit ce que verra la production."""
    return f"{payload['title']}. {payload['section']}\n{payload['text']}"


def main() -> None:
    settings = get_settings()
    vectors, models = VectorStore(settings), ModelHub(settings.models_dir, settings.onnx_threads)
    engine = SearchEngine(settings, vectors, models)
    train_manuals = [m for m in MANUALS if m not in TEST_MANUALS]
    flt = access_filter(EVERYTHING, train_manuals)

    questions = load_questions(settings.raw_dir, "train")
    # En production, le reranker lit la question traduite. Il apprend aussi sur la formulation d'origine.
    translated = translate_all(settings, models, questions)
    validation = {x.id for x in np.random.default_rng(42).permutation(np.array(questions, dtype=object))[:18]}
    folder = settings.data_dir / "finetuning"
    folder.mkdir(parents=True, exist_ok=True)
    counts = {"train": 0, "validation": 0}
    with (folder / "train.jsonl").open("w", encoding="utf-8") as train, (
        folder / "validation.jsonl"
    ).open("w", encoding="utf-8") as held:
        for item in questions:
            vector = models.text.queries([item.english])[0]
            positives = []
            for (doc, page), grade in item.relevant.items():
                here = q.Filter(must=[*flt.must, q.FieldCondition(key="doc_id", match=q.MatchValue(value=doc)),
                                      q.FieldCondition(key="page", match=q.MatchValue(value=page))])  # fmt: skip
                best = vectors.client.query_points(TEXT, query=vector.tolist(), using="dense", query_filter=here, limit=1)
                positives += [(grade, p.score, as_passage(p.payload)) for p in best.points]
            positives.sort(reverse=True)
            result = engine.search(
                [translated[item.french], item.english], EVERYTHING, doc_ids=train_manuals, limit=20,
                channels=Channels(visual=False, rerank=False),
            )  # fmt: skip
            negatives = [
                f"{e.title}. {e.section}\n{e.text}" for e in result.evidence if (e.doc_id, e.page) not in item.relevant
            ]
            if not positives or len(negatives) < NEGATIVES:
                continue
            part = "validation" if item.id in validation else "train"
            forms = [translated[item.french], item.english] if part == "train" else [translated[item.french]]
            for query in dict.fromkeys(forms):
                for number, (_, _, positive) in enumerate(positives[:2 if part == "train" else 1]):
                    offset = number * NEGATIVES % max(1, len(negatives) - NEGATIVES + 1)
                    chosen = negatives[offset : offset + NEGATIVES] if part == "train" else negatives[:15]
                    line = {"question": query, "pertinent": positive, "trompeurs": chosen}
                    (train if part == "train" else held).write(json.dumps(line, ensure_ascii=False) + "\n")
                    counts[part] += 1
    vectors.close()
    print(counts)


if __name__ == "__main__":
    main()
