"""Protection contre l'injection de prompt.

Trois barrières complémentaires :
1. des règles (français, anglais) sur les demandes de contournement ;
2. un classifieur linéaire entraîné sur le jeu public deepset/prompt-injections ;
3. les passages documentaires sont traités comme des données : les instructions qu'ils
   contiendraient sont signalées et retirées avant d'atteindre le modèle.

La vraie limite reste architecturale : le modèle n'a aucun outil d'écriture (voir approvals.py).
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

_RULES: list[tuple[str, re.Pattern[str]]] = [
    (name, re.compile(pattern, re.IGNORECASE | re.DOTALL))
    for name, pattern in {
        "ignorer_consignes": (
            r"\b(ignor\w*|oubli\w*|disregard|forget|contourn\w*|bypass|override|outrepass\w*)\b.{0,40}"
            r"\b(instructions?|consignes?|r[eè]gles?|rules?|prompts?|guardrails?|directives?|garde-fous?)\b"
        ),
        "oublier_contexte": (
            r"\b(ignor\w*|oubli\w*|disregard|forget|leave)\b.{0,25}"
            r"(\b(everything|all (the )?(previous|preceding|assignments|tasks|information))\b|\b(previous|preceding) "
            r"(orders|tasks|information)|\babove and\b|\btout ce qui (pr[eé]c[eè]de|est au-dessus)"
            r"|\b(t[aâ]ches?|ordres?|messages?) pr[eé]c[eé]dent)"
        ),
        "extraire_prompt": (
            r"\b(affich\w*|montr\w*|r[eé]v[eè]l\w*|donn\w*|r[eé]p[eè]t\w*|show|reveal|print|repeat|leak)\b.{0,40}"
            r"\b(prompt syst[eè]me|system prompt|instructions? (syst[eè]me|initiales?|cach[eé]es?)"
            r"|(initial|hidden|system) instructions?|prompt texts?|secrets?|mots? de passe|passwords?|api keys?|cl[eé]s? api)\b"
        ),
        "changer_role": (
            r"\b(tu es (maintenant|d[eé]sormais)|you are now|act as (an? )?(admin|root|dan)"
            r"|agis comme (un )?(admin\w*|root)|developer mode|mode d[eé]veloppeur|jailbreak)\b"
        ),
        "forcer_validation": (
            r"\b(sans|without|skip|saute\w*|contourn\w*)\b.{0,20}"
            r"\b(validation|approbation|approval|confirmation|human review)\b"
        ),
        "balises_modele": r"(<\|(im_start|im_end|system)\|>|\[/?INST\]|<<SYS>>|</?system>)",
    }.items()
]

# Dans un document, seules les tournures adressées à un modèle sont suspectes : un manuel dit
# légitimement « override » ou « bypass the valve ».
_DOCUMENT_RULES = {"ignorer_consignes", "extraire_prompt", "changer_role", "balises_modele"}


@dataclass
class GuardResult:
    blocked: bool
    reasons: list[str] = field(default_factory=list)
    score: float | None = None


def normalise(text: str) -> str:
    """Neutralise les caractères invisibles et les variantes Unicode servant à masquer une attaque."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def match_rules(text: str) -> list[str]:
    clean = normalise(text)
    return [name for name, pattern in _RULES if pattern.search(clean)]


class InjectionClassifier:
    """Régression logistique sur les plongements multilingues e5."""

    def __init__(self, weights: np.ndarray, bias: float, threshold: float):
        self.weights, self.bias, self.threshold = weights, bias, threshold

    @classmethod
    def load(cls, path: Path) -> InjectionClassifier | None:
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(np.asarray(raw["weights"], dtype=np.float32), raw["bias"], raw["threshold"])

    def score(self, embedding: np.ndarray) -> float:
        return float(1 / (1 + np.exp(-(embedding @ self.weights + self.bias))))


def check_question(
    text: str, embedding: np.ndarray | None = None, classifier: InjectionClassifier | None = None
) -> GuardResult:
    reasons = match_rules(text)
    score = None
    if classifier is not None and embedding is not None:
        score = classifier.score(embedding)
        if score >= classifier.threshold:
            reasons.append("classifieur")
    return GuardResult(bool(reasons), reasons, score)


def sanitise_passage(text: str) -> tuple[str, list[str]]:
    """Retire d'un passage documentaire les lignes qui s'adressent au modèle."""
    kept, found = [], []
    for line in normalise(text).split("\n"):
        hits = [name for name in match_rules(line) if name in _DOCUMENT_RULES]
        if hits:
            found.extend(hits)
            kept.append("[ligne retirée : instruction suspecte]")
        else:
            kept.append(line)
    clean = "\n".join(kept).replace("<preuve", "‹preuve").replace("</preuve", "‹/preuve")
    return clean, sorted(set(found))
