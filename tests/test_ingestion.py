"""Lecture des PDF, sur un vrai manuel en deux colonnes."""

from maintidoc.ingest.pdf import is_toc, join_lines, read_pdf, split_text

from .conftest import MANUAL


def test_colonnes_lues_l_une_apres_l_autre():
    text = " ".join(" ".join(c.text for p in read_pdf(MANUAL) for c in p.chunks).split())
    assert "shall be replaced when worn to one-half original thickness" in text
    assert "protection against accidental shock only" in text
    assert "withstand a maximum of 3000 volts of electricity to ground" in text


def test_mots_coupes():
    assert join_lines(["The magne-", "sium part", "is MIL-", "STD"]) == "The magnesium part is MIL- STD"


def test_sommaire_ecarte():
    assert is_toc("\n".join(f"{i} Chapitre ........ {i}" for i in range(6)))
    assert not is_toc("Serrer l'écrou.\n" * 6)


def test_passages_bornes_et_recouvrants():
    chunks = split_text([("1.1 Titre", f"Phrase numéro {i}. " * 12) for i in range(12)], 3, "texte")
    assert len(chunks) > 1 and all(len(c.text) <= 1300 and c.page == 3 for c in chunks)
