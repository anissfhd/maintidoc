"""Questions d'évaluation ViDoRe V3 : écrites et annotées par des humains, traduites en français."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pyarrow.parquet as pq

from maintidoc.evaluation.corpus import MANUALS

# La séparation se fait par MANUEL et non par question : le reranker adapté est jugé sur des
# documents dont il n'a vu aucune page pendant l'entraînement.
TEST_MANUALS = frozenset({
    "TO_1-1-691", "TO_00-25-172", "TO_00-25-172CL-1", "TO_00-25-172CL-3", "TO_00-25-172CL-4", "TO_00-25-172CL-5",
    "AFD-091005-056", "TO_35-1-3", "TO_1-1-8",
})  # fmt: skip


@dataclass(frozen=True)
class EvalQuestion:
    id: int
    french: str
    english: str
    answer: str
    english_answer: str
    relevant: dict[tuple[str, int], int]
    content: tuple[str, ...]
    split: str


def load_questions(raw: Path, split: str = "tout") -> list[EvalQuestion]:
    folder = raw / "vidore"
    pages = {
        r["corpus_id"]: (r["doc_id"], r["page_number_in_doc"] + 1)  # le jeu compte les pages à partir de 0
        for r in pq.read_table(folder / "pages.parquet").to_pylist()
    }
    relevant: dict[int, dict[tuple[str, int], int]] = defaultdict(dict)
    for row in pq.read_table(folder / "qrels.parquet").to_pylist():
        relevant[row["query_id"]][pages[row["corpus_id"]]] = row["score"]
    rows = pq.read_table(folder / "queries.parquet").to_pylist()
    # Les 6 traductions d'une même question partagent les mêmes pages et le même rang dans leur langue.
    by_language: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_language[row["language"]].append(row)
    questions = []
    for english, french in zip(by_language["english"], by_language["french"], strict=True):
        if relevant[english["query_id"]] != relevant[french["query_id"]]:
            raise ValueError("Les traductions ne sont pas alignées")
        targets = relevant[french["query_id"]]
        documents = {doc for doc, _ in targets}
        if not targets or not documents <= MANUALS.keys():
            continue  # une page pertinente manque au corpus retenu
        part = "test" if documents <= TEST_MANUALS else "train" if not documents & TEST_MANUALS else ""
        if part and split in (part, "tout"):
            questions.append(
                EvalQuestion(french["query_id"], french["query"], english["query"], french["answer"] or "",
                             english["answer"] or "", targets,
                             tuple(french["content_type"] or ()), part)
            )  # fmt: skip
    return questions
