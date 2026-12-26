"""Entraîne le classifieur d'injection : régression logistique sur les plongements e5.

Données : deepset/prompt-injections (Apache 2.0). Les questions de maintenance de la partie
« train » servent d'exemples légitimes, pour ne pas bloquer le vocabulaire du métier.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from maintidoc.config import get_settings
from maintidoc.evaluation.dataset import load_questions
from maintidoc.retrieval.models import ModelHub

MAX_FALSE_ALARMS = 0.01


def load_split(raw: Path, split: str) -> tuple[list[str], np.ndarray]:
    rows = pq.read_table(raw / f"prompt_injections/{split}.parquet").to_pylist()
    return [r["text"] for r in rows], np.array([r["label"] for r in rows])


def fit(x: np.ndarray, y: np.ndarray, decay: float = 1e-4, steps: int = 3000, rate: float = 1.0):
    """Descente de gradient à classes équilibrées ; NumPy suffit pour 384 poids."""
    weights, bias = np.zeros(x.shape[1]), 0.0
    balance = np.where(y == 1, len(y) / (2 * y.sum()), len(y) / (2 * (len(y) - y.sum())))
    for _ in range(steps):
        error = (1 / (1 + np.exp(-(x @ weights + bias))) - y) * balance
        weights -= rate * (x.T @ error / len(y) + decay * weights)
        bias -= rate * error.mean()
    return weights, bias


def main() -> None:
    settings = get_settings()
    texts, labels = load_split(settings.raw_dir, "train")
    questions = load_questions(settings.raw_dir, "train")
    normal = [q.french for q in questions] + [q.english for q in questions]
    x = ModelHub(settings.models_dir, settings.onnx_threads).text.queries(texts + normal)
    y = np.concatenate([labels, np.zeros(len(normal))])
    # Seuil choisi en validation croisée à 5 parties, jamais sur la partie test.
    folds, scores = np.random.default_rng(7).integers(0, 5, len(y)), np.zeros(len(y))
    for fold in range(5):
        weights, bias = fit(x[folds != fold], y[folds != fold])
        scores[folds == fold] = 1 / (1 + np.exp(-(x[folds == fold] @ weights + bias)))
    threshold = max(0.5, float(np.quantile(scores[y == 0], 1 - MAX_FALSE_ALARMS)))
    weights, bias = fit(x, y)
    target = settings.models_dir / "garde/classifieur.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({"weights": [round(float(w), 6) for w in weights], "bias": float(bias), "threshold": threshold})
    )
    print(f"{len(y)} exemples, seuil {threshold:.3f}, rappel croisé {(scores[y == 1] >= threshold).mean():.3f}")


if __name__ == "__main__":
    main()
