"""Validation des citations : chaque affirmation doit renvoyer à une preuve qui la contient."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_CITATION = re.compile(r"\[(\d{1,2}(?:\s*[,;]\s*\d{1,2})*)\]")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SENTENCE = re.compile(r"(?<=[.!?;:])\s+(?=[A-ZÀ-Ý0-9«\[-])|\n+")
_MARKER = re.compile(r"^\s*(\d{1,2}[.)]|[-*•])\s+")
_FILLER = re.compile(r"^(?:voici|selon les (?:manuels|preuves)|en résumé|remarque)\b.{0,80}:$", re.IGNORECASE)


@dataclass
class Verification:
    valid: bool
    coverage: float
    cited: list[int]
    issues: list[str] = field(default_factory=list)


def cited_numbers(text: str) -> list[int]:
    found = [int(n) for group in _CITATION.findall(text) for n in re.split(r"\s*[,;]\s*", group)]
    return list(dict.fromkeys(found))


def sentences(answer: str) -> list[str]:
    parts = []
    for part in _SENTENCE.split(answer):
        part = part.strip()
        text = _CITATION.sub("", part).strip(" -*•.;:")
        if not text and parts:  # « Phrase. [1] » : la citation appartient à la phrase précédente
            parts[-1] += f" {part}"
        elif len(text) >= 12 and not _FILLER.match(part):
            parts.append(part)
    return parts


def tidy(answer: str, limit: int = 8) -> str:
    """Retire les phrases répétées, puis la dernière si la limite de longueur l'a coupée."""
    seen: set[str] = set()
    lines: list[tuple[str, list[str]]] = []
    for line in answer.split("\n"):
        line = re.sub(r"^\s*\[\d{1,2}\]\s+(?=\w)", "", line)  # « [1] Phrase » : numéro de liste, pas une source
        marker = _MARKER.match(line)
        kept: list[str] = []
        for sentence in _SENTENCE.split(line[marker.end() :] if marker else line):
            sentence = sentence.strip()
            key = re.sub(r"\W+", " ", _CITATION.sub("", sentence)).strip().lower()
            if not key and kept:  # « Phrase. [1] »
                kept[-1] += f" {sentence}"
            elif key and key not in seen and len(seen) < limit:
                seen.add(key)
                kept.append(sentence)
        if kept:
            lines.append((marker.group(1) if marker else "", kept))
    if lines and sum(len(kept) for _, kept in lines) > 1 and not re.search(r"[.!?:»\])*]$", lines[-1][1][-1]):
        lines[-1][1].pop()
    result, number = [], 0
    for marker, kept in lines:
        if not kept:
            continue
        if marker[:1].isdigit():
            number += 1
            marker = f"{number}."
        result.append(f"{marker} {' '.join(kept)}".strip())
    return "\n".join(result)


_INTRO = re.compile(r":\s*(?:\[[\d,\s]+\]\s*)*\.?\s*$")


def keep_cited(answer: str) -> tuple[str, int]:
    """Supprime toute phrase sans citation. Une ligne d'introduction finie par « : » reste si une liste la suit."""
    removed, result = 0, []
    for line in answer.split("\n"):
        marker = _MARKER.match(line)
        kept = []
        for sentence in _SENTENCE.split(line[marker.end() :] if marker else line):
            if cited_numbers(sentence) or sentence.rstrip().endswith(":"):
                kept.append(sentence.strip())
            elif sentence.strip():
                removed += 1
        if kept:
            result.append(f"{marker.group(0).strip()} {' '.join(kept)}" if marker else " ".join(kept))
    # Une introduction qui n'introduit plus rien disparaît aussi.
    useful = [line for i, line in enumerate(result) if i + 1 < len(result) or (cited_numbers(line) and not _INTRO.search(line))]
    return "\n".join(useful if any(cited_numbers(line) for line in useful) else []), removed


@dataclass
class Part:
    text: str
    sources: list[int]


@dataclass
class Line:
    marker: str
    parts: list[Part]


def split_answer(answer: str) -> list[Line]:
    """Sépare numéros de liste, phrases et citations, pour ne traduire que les phrases."""
    lines = []
    for line in answer.split("\n"):
        marker = _MARKER.match(line)
        parts = []
        for sentence in _SENTENCE.split(line[marker.end() :] if marker else line):
            body = re.sub(r"\s+([.,])", r"\1", _CITATION.sub("", sentence)).strip()
            if body:
                parts.append(Part(body, cited_numbers(sentence)))
        if parts:
            lines.append(Line(marker.group(0).strip() if marker else "", parts))
    return lines


def _numbers(text: str) -> set[str]:
    values = set()
    for raw in _NUMBER.findall(text):
        values.add(raw.replace(",", "."))
        values.add(re.sub(r"[.,]", "", raw))
    return values


_EXCEPTION = re.compile(r"\b(unless|except(?:ing|ion)?|other than|only (?:if|when))\b", re.I)
_EXCEPTION_KEPT = re.compile(
    r"\b(unless|except\w*|other than|only|without|sauf|hormis|excepté|seulement|uniquement|sans)\b|à moins", re.I
)


def loses_exception(claim: str, passages: list[str]) -> bool:
    """Vrai si une valeur n'apparaît dans la page qu'avec une exception que la phrase ne dit pas.

    Cas réel : « 25 PSI sauf avec un pantographe » était devenu « 25 PSI avec un pantographe ».
    """
    if _EXCEPTION_KEPT.search(claim):
        return False
    texts = [" ".join(p.split()) for p in passages]
    for value in set(_NUMBER.findall(_CITATION.sub("", _MARKER.sub("", claim)))):
        found = [
            s for text in texts for s in _SENTENCE.split(text) if re.search(rf"(?<![\w.,-]){re.escape(value)}(?![\w-])", s)
        ]
        if found and all(_EXCEPTION.search(s) for s in found):
            return True
    return False


_AIRCRAFT = re.compile(r"\b[A-Z]{1,3}-\d{1,3}(?=[A-Z]?\b)")


def about_other_aircraft(question: str, passages: list[str]) -> bool:
    """Vrai si la question nomme un appareil et que les pages citées ne nomment que d'autres appareils.

    Cas réel : la limite du H-60 était présentée dans une réponse sur l'AV-8.
    """
    asked = set(_AIRCRAFT.findall(question))
    named = set(_AIRCRAFT.findall(" ".join(passages)))
    return bool(asked and named and not asked & named)


def verify(answer: str, evidence: list[dict[str, Any]]) -> Verification:
    by_number = {e["number"]: e for e in evidence}
    cited = cited_numbers(answer)
    issues = [f"citation inexistante [{n}]" for n in cited if n not in by_number]
    parts = sentences(answer)
    covered = 0
    for part in parts:
        numbers = [n for n in cited_numbers(part) if n in by_number]
        covered += bool(numbers)
        # Une valeur (couple, pression, délai) absente des preuves citées est le pire des cas en maintenance.
        body = re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", _CITATION.sub("", part))
        sources = [by_number[n] for n in numbers] or list(by_number.values())
        known = _numbers(" ".join(f"{s['title']} {s['section']} {s['page']} {s['text']}" for s in sources))
        missing = [v for v in _NUMBER.findall(body) if not {v.replace(",", "."), re.sub(r"[.,]", "", v)} & known]
        if missing:
            issues.append(f"valeur absente des preuves : {', '.join(missing)}")
    coverage = covered / len(parts) if parts else 0.0
    if parts and coverage < 0.5:
        issues.append("affirmations sans citation")
    if not parts:
        issues.append("réponse vide")
    return Verification(not issues, round(coverage, 2), [n for n in cited if n in by_number], issues)


def drop_unknown(answer: str, known: set[int]) -> str:
    def keep(match: re.Match[str]) -> str:
        numbers = [n for n in re.split(r"\s*[,;]\s*", match.group(1)) if int(n) in known]
        return f"[{', '.join(numbers)}]" if numbers else ""

    return _CITATION.sub(keep, answer)
