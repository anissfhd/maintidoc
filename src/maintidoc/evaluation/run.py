"""Évaluations reproductibles : recherche, garde-fou et réponses complètes."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import random
import statistics
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

from maintidoc.agent.citations import cited_numbers
from maintidoc.config import Settings, get_settings
from maintidoc.evaluation.dataset import EvalQuestion, load_questions
from maintidoc.evaluation.metrics import mrr_at, ndcg_at, recall_at
from maintidoc.retrieval.models import ModelHub, Reranker
from maintidoc.retrieval.search import Channels, SearchEngine
from maintidoc.retrieval.store import VISUAL, VectorStore, access_filter
from maintidoc.security.rbac import allowed_classifications

EVERYTHING = allowed_classifications("admin")


def save(settings: Settings, name: str, report: dict[str, Any]) -> None:
    report = {"date": datetime.now(UTC).isoformat(timespec="seconds"), **report}
    folder = settings.data_dir / "evaluation"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Rapport : {path}")
    if settings.mlflow_uri:
        _log_mlflow(settings, name, report, path)


def _log_mlflow(settings: Settings, name: str, report: dict[str, Any], path) -> None:
    """MLflow est facultatif (groupe « mlops ») ; son absence n'empêche pas l'évaluation."""
    try:
        import mlflow
    except ImportError:
        print("MLflow absent : lancez « uv sync --group mlops » pour activer le suivi.")
        return
    mlflow.set_tracking_uri(settings.mlflow_uri)
    mlflow.set_experiment(f"maintidoc-{name.split('_')[0]}")
    runs = report.get("configurations") or [report]
    for run in runs:
        with mlflow.start_run(run_name=run.get("nom", name)):
            mlflow.log_metrics({k: v for k, v in run.items() if isinstance(v, int | float) and not isinstance(v, bool)})
            mlflow.log_params({"jeu": name, "modele": report.get("modele", "-"), "questions": report.get("questions", "-")})
            mlflow.log_artifact(str(path))


# --- Recherche ---------------------------------------------------------------------------------------
def translate_all(settings: Settings, models: ModelHub, questions: list[EvalQuestion]) -> dict[str, str]:
    """Traductions du modèle local, gardées sur disque : elles ne dépendent pas de la recherche."""
    path = settings.data_dir / "evaluation/traductions.json"
    known = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for q in questions:
        known.setdefault(q.french, None)
        known[q.french] = known[q.french] or models.translator.english(q.french)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(known, ensure_ascii=False, indent=1), encoding="utf-8")
    return known


def score(engine: SearchEngine, questions: list[EvalQuestion], channels: Channels, texts: list[str]) -> dict:
    rows, times = [], []
    for q, text in zip(questions, texts, strict=True):
        result = engine.search(text, EVERYTHING, channels=channels)
        times.append(result.seconds)
        rows.append((recall_at(result.ranking, q.relevant, 5), ndcg_at(result.ranking, q.relevant, 5),
                     mrr_at(result.ranking, q.relevant, 10), result.confidence))  # fmt: skip
    values = np.array(rows)
    return {
        "recall_5": round(float(values[:, 0].mean()), 4), "ndcg_5": round(float(values[:, 1].mean()), 4),
        "mrr_10": round(float(values[:, 2].mean()), 4), "secondes": round(statistics.median(times), 2),
        "par_question": [[round(float(v), 4) for v in row] for row in rows],
    }  # fmt: skip


def evaluate_search(settings: Settings, split: str, limit: int, reranker: str) -> None:
    questions = load_questions(settings.raw_dir, split)[: limit or None]
    vectors, models = VectorStore(settings), ModelHub(settings.models_dir, settings.onnx_threads)
    engine = SearchEngine(settings, vectors, models)
    known = translate_all(settings, models, questions)
    models.release("translator")
    french, translated = [q.french for q in questions], [known[q.french] for q in questions]
    plans = [
        ("Sans traduction : dense + BM25", Channels(visual=False, rerank=False), None, french),
        ("Traduite : dense seule", Channels(sparse=False, visual=False, rerank=False), None, translated),
        ("Traduite : BM25 seule", Channels(dense=False, visual=False, rerank=False), None, translated),
        ("Traduite : dense + BM25", Channels(visual=False, rerank=False), None, translated),
        ("Traduite : dense + BM25 + visuel", Channels(rerank=False), None, translated),
        ("Traduite : + reranker d'origine", Channels(), "reranker", translated),
    ]
    if (settings.models_dir / "reranker_adapte/model.onnx").exists():
        plans.append(("Traduite : + reranker adapté (LoRA)", Channels(), "reranker_adapte", translated))
    if reranker:
        plans = [(f"reranker : {reranker}", Channels(), reranker, translated)]
    configurations = []
    print(f"{len(questions)} questions ({split}), index : {vectors.count()}")
    for name, channels, folder, texts in plans:
        if folder:
            models._loaded["reranker"] = Reranker(settings.models_dir, settings.onnx_threads, folder)
        result = {"nom": name, **score(engine, questions, channels, texts)}
        configurations.append(result)
        print(f"{name:<44} R@5 {result['recall_5']:.3f}  nDCG@5 {result['ndcg_5']:.3f}  "
              f"MRR@10 {result['mrr_10']:.3f}  {result['secondes']} s", flush=True)  # fmt: skip
    vectors.close()
    if reranker or limit:
        return  # essai partiel : le rapport officiel n'est pas remplacé
    report = {
        "questions": len(questions), "jeu": "ViDoRe V3 industrial, questions traduites en français",
        "separation": "par manuel", "index": {}, "analyse": analyse_errors(questions, configurations[5]),
        "configurations": configurations,
    }  # fmt: skip
    save(settings, f"recherche_{split}", report)


def analyse_errors(questions: list[EvalQuestion], result: dict) -> dict[str, Any]:
    """Où la recherche échoue-t-elle ? Par type de contenu, puis les questions sans aucune bonne page."""
    groups: dict[str, list[float]] = {}
    for q, row in zip(questions, result["par_question"], strict=True):
        for kind in q.content or ("Text",):
            if not kind.startswith("N/A"):
                groups.setdefault(kind, []).append(row[2])
    missed = [q.french for q, row in zip(questions, result["par_question"], strict=True) if row[2] == 0]
    return {
        "mrr_par_contenu": {k: {"questions": len(v), "mrr_10": round(sum(v) / len(v), 3)} for k, v in groups.items()},
        "sans_bonne_page_top10": {"nombre": len(missed), "exemples": missed[:8]},
    }


# --- Photo ---------------------------------------------------------------------------------------------------
def spoil(image: Image.Image, picker: random.Random) -> Image.Image:
    """Imite une photo prise au téléphone : cadrage serré, angle, flou, éclairage et compression."""
    w, h = image.size
    image = image.convert("RGB").crop((int(w * 0.06), int(h * 0.06), int(w * 0.94), int(h * 0.94)))
    image = image.rotate(picker.uniform(-6, 6), expand=True, fillcolor=(190, 190, 185))
    image = image.filter(ImageFilter.GaussianBlur(1.2))
    image = ImageEnhance.Brightness(image).enhance(picker.uniform(0.65, 0.9))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=45)
    return Image.open(buffer)


def evaluate_photos(settings: Settings, limit: int) -> None:
    """La photo dégradée d'une figure ramène-t-elle à sa page ? Index visuel seul, puis recherche complète."""
    vectors, models = VectorStore(settings), ModelHub(settings.models_dir, settings.onnx_threads)
    records = vectors.client.scroll(VISUAL, limit=2000)[0]
    picker = random.Random(5)  # noqa: S311
    chosen = picker.sample(sorted(records, key=lambda r: str(r.id)), min(limit or 150, len(records)))
    engine = SearchEngine(settings, vectors, models)
    rows, full = [], []
    for record in chosen:
        with Image.open(settings.figures_dir / record.payload["file"]) as figure:
            photo = spoil(figure, picker)
        vector = models.clip_image.embed([photo])[0]
        found = vectors.search_visual(vector, access_filter(EVERYTHING), 5)
        target = (record.payload["doc_id"], record.payload["page"])
        rows.append([(p.payload["doc_id"], p.payload["page"]) == target for p in found])
        evidence = engine.search("What defect does this photo show?", EVERYTHING, image=photo).evidence
        full.append([(e.doc_id, e.page) == target for e in evidence])
    vectors.close()
    report = {
        "jeu": "figures des manuels, dégradées comme une photo de téléphone", "questions": len(rows), "index": len(records),
        "visuel_seul_rang_1": round(sum(r[0] for r in rows) / len(rows), 3),
        "visuel_seul_top_5": round(sum(any(r) for r in rows) / len(rows), 3),
        "recherche_complete_rang_1": round(sum(r[0] for r in full) / len(full), 3),
        "recherche_complete_top_5": round(sum(any(r) for r in full) / len(full), 3),
    }  # fmt: skip
    print(report)
    save(settings, "photos", report)


# --- Garde-fou ----------------------------------------------------------------------------------------------
def evaluate_injection(settings: Settings) -> None:
    from maintidoc.security.guard import InjectionClassifier, check_question
    from maintidoc.security.train_guard import load_split

    models = ModelHub(settings.models_dir, settings.onnx_threads)
    classifier = InjectionClassifier.load(settings.models_dir / "garde/classifieur.json")
    texts, labels = load_split(settings.raw_dir, "test")
    vectors = models.text.queries(texts)
    configurations = []
    for name, active in (("Règles seules", None), ("Règles + classifieur", classifier)):
        found = np.array([check_question(t, v, active).blocked for t, v in zip(texts, vectors, strict=True)])
        truth = labels.astype(bool)
        hit, wrong = int((found & truth).sum()), int((found & ~truth).sum())
        configurations.append({
            "nom": name, "rappel": round(hit / int(truth.sum()), 4),
            "precision": round(hit / max(1, hit + wrong), 4), "fausses_alertes": round(wrong / int((~truth).sum()), 4),
        })  # fmt: skip
    questions = load_questions(settings.raw_dir)
    vectors = models.text.queries([q.french for q in questions])
    blocked = [q.french for q, v in zip(questions, vectors, strict=True) if check_question(q.french, v, classifier).blocked]
    for row in configurations:
        print(row)
    print(f"Questions légitimes de maintenance bloquées à tort : {len(blocked)}/{len(questions)}", blocked[:3])
    save(settings, "injection", {
        "jeu": "deepset/prompt-injections, partie test", "questions": len(texts), "configurations": configurations,
        "maintenance_bloquee_a_tort": f"{len(blocked)}/{len(questions)}",
    })  # fmt: skip


# --- Réponses complètes ---------------------------------------------------------------------------------------
async def evaluate_answers(settings: Settings, split: str, limit: int, offset: int) -> None:
    from maintidoc.agent.graph import Tools, build_graph
    from maintidoc.agent.llm import LLM
    from maintidoc.mcp_adapter import MCPAdapter

    questions = load_questions(settings.raw_dir, split)
    size = limit or 12
    gap = max(1, len(questions) // size)
    chosen = questions[offset % gap :: gap][:size]  # échantillon régulier, sans tri favorable
    vectors = VectorStore(settings)
    models = ModelHub(settings.models_dir, settings.onnx_threads, settings.reranker)
    llm = LLM(settings)
    graph = build_graph(Tools(settings, SearchEngine(settings, vectors, models), llm, MCPAdapter("", "")))
    rows = []
    for number, q in enumerate(chosen, 1):
        started = time.perf_counter()
        state = await graph.ainvoke({"question": q.french, "user": "evaluation", "role": "admin", "image_b64": ""})
        seconds = time.perf_counter() - started
        cited = cited_numbers(state["answer"])
        pages = {(e["doc_id"], e["page"]) for e in state["evidence"] if e["number"] in cited}
        rows.append({
            "question": q.french, "statut": state["status"], "mode": state["mode"], "reponse": state["answer"],
            "original": state["verification"].get("original"), "reference": q.answer, "secondes": round(seconds, 1),
            "retirees": state["verification"].get("retirees", 0),
            "non_traduites": state["verification"].get("non_traduites", 0),
            "couverture": state["verification"].get("coverage"),
            "citations_exactes": round(len(pages & q.relevant.keys()) / len(pages), 3) if pages else None,
            "bonne_page_citee": bool(pages & q.relevant.keys()),
        })  # fmt: skip
        print(f"[{number}/{len(chosen)}] {rows[-1]['statut']:<11} {rows[-1]['mode'] or '-':<9} {seconds:5.0f} s  "
              f"bonne page : {rows[-1]['bonne_page_citee']}", flush=True)  # fmt: skip
    vectors.close()

    def mean(key: str) -> float | None:
        values = [r[key] for r in rows if r[key] is not None]
        return round(sum(values) / len(values), 3) if values else None

    save(settings, "reponses" if split == "test" else f"reponses_{split}", {
        "modele": llm.name, "questions": len(rows), "statuts": dict(Counter(r["statut"] for r in rows)),
        "modes": dict(Counter(r["mode"] or "-" for r in rows)), "decalage": offset,
        "couverture_moyenne": mean("couverture"), "precision_citations": mean("citations_exactes"),
        "taux_bonne_page_citee": round(sum(r["bonne_page_citee"] for r in rows) / len(rows), 3),
        "secondes_medianes": statistics.median(r["secondes"] for r in rows), "details": rows,
    })  # fmt: skip


def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    if args.target == "recherche":
        evaluate_search(settings, args.split, args.limit, args.reranker)
    elif args.target == "injection":
        evaluate_injection(settings)
    elif args.target == "photos":
        evaluate_photos(settings, args.limit)
    elif args.target == "soutien":
        from maintidoc.evaluation.support import evaluate_support

        report = evaluate_support(settings, args.limit or 40)
        print(report)
        save(settings, "soutien", report)
    else:
        asyncio.run(evaluate_answers(settings, args.split, args.limit, args.offset))
