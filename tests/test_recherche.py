"""Choix de langue, ordre des preuves et rôle du reranker."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from maintidoc.retrieval.models import looks_french, restore_codes
from maintidoc.retrieval.search import SearchEngine, _Candidate
from tests.conftest import FakeModels


@pytest.mark.parametrize("text", [
    "Quand faut-il remplacer un tapis isolant ?", "fuite hydraulique au train avant", "Quel couple de serrage ?",
    "nettoyage de l'aluminium",
])  # fmt: skip
def test_francais_reconnu(text):
    assert looks_french(text)


@pytest.mark.parametrize("text", [
    "How do I clean titanium?", "Which type of hose is required for the AV-8?", "MIL-PRF-23377", "",
])  # fmt: skip
def test_anglais_et_references_non_traduits(text):
    assert not looks_french(text)


def test_references_restaurees_apres_traduction():
    assert restore_codes("Pression de l'AV-8 ?", "Pressure of the VA-8?") == "Pressure of the AV-8?"  # cas réel
    assert restore_codes("Primaire MIL-PRF-23377 ?", "Primer?") == "Primer? MIL-PRF-23377"
    assert restore_codes("Selon le TO 1-1-691 sur F-16", "According to TO 1-1-691 on F-16").endswith("on F-16")


def candidate(page: int, text: str, fused: float) -> _Candidate:
    return _Candidate({"doc_id": "D", "page": page, "title": "T", "section": "S", "text": text}, fused=fused)


def test_reranker_decide_en_texte_et_vote_avec_une_photo():
    engine = SearchEngine(SimpleNamespace(), None, FakeModels)
    head = [candidate(1, "unrelated corrosion words", 0.9), candidate(2, "insulating matting replacement", 0.1)]
    engine._rerank(["insulating matting replacement"], head, vote=False)
    assert head[1].fused > head[0].fused
    head = [candidate(1, "unrelated corrosion words", 0.9), candidate(2, "insulating matting replacement", 0.1)]
    engine._rerank(["insulating matting replacement"], head, vote=True)
    assert head[0].fused > head[1].fused  # la photo garde le dernier mot


def test_selection_deux_passages_par_page_sans_doublon():
    texts = ["clean the metal with solvent", "dry the surface before paint", "third passage about hoses"]
    ranked = [candidate(1, t, 1.0) for t in texts] + [candidate(2, texts[0], 0.5), candidate(3, "torque the bolts", 0.4)]
    chosen = SearchEngine._select(ranked, 5)
    assert [c.payload["page"] for c in chosen] == [1, 1, 3]
