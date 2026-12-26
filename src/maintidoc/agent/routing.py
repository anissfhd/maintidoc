"""Aiguillage déterministe : rapide, testable et indépendant du modèle.

Le modèle n'est consulté que si la demande vise un appareil sans dire clairement quoi en faire.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

EQUIPMENT = re.compile(r"\bN[- ]?(\d{1,5}[A-HJ-NP-Z]{0,2})\b", re.IGNORECASE)
_ATA = re.compile(r"\bATA\s*(\d{2,4})\b", re.IGNORECASE)

_CREATE = re.compile(
    r"\b(cre(e|er|ez|ons)|ouvr(e|ir|ez)|prepar(e|er|ez)|redig(e|er|ez)|fai(s|re|tes)|signal(e|er|ez)|declar(e|er|ez))\b"
    r".{0,40}\b(tickets?|demandes? d.intervention|bons? de travail|anomalies?)\b"
)
_TICKETS = re.compile(r"\b(tickets?|travaux (ouverts|differes|en attente)|defauts? differes?)\b")
_HISTORY = re.compile(
    r"\b(historiques?|antecedents?|dernier(e?s)? (defauts?|pannes?|rapports?|evenements?|interventions?)|"
    r"deja (eu|connu|signale)|pannes? recurrentes?|rapports? d.incidents?)\b"
)
_MANUAL = re.compile(
    r"\b(procedures?|manuels?|comment|quel(le)?s? (est|sont|produits?|etapes?|precautions?|outils?)|nettoy\w*|"
    r"inspect\w*|repar(er|ation)|couple|etapes?|precautions?|que faire|consignes?|norme)\b"
)
_GREETING = re.compile(r"^(bonjour|salut|bonsoir|hello|aide|help|merci|que (peux|sais)[- ]tu faire)\b[\s!?.,]*$")

# Mot-clé français → terme présent dans les rapports FAA, rédigés en anglais.
KEYWORDS = {
    "corrosion": "CORRO", "corrode": "CORRO", "fissure": "CRACK", "crique": "CRACK", "fuite": "LEAK",
    "fumee": "SMOKE", "odeur": "ODOR", "usure": "WORN", "casse": "BROKEN", "hydraulique": "HYD",
    "porte": "DOOR", "train": "GEAR", "frein": "BRAKE", "pneu": "TIRE", "volet": "FLAP", "eclairage": "LIGHT",
}  # fmt: skip

_PRIORITIES = [
    ("critique", r"\b(critiques?|immobilise|aog|cloue au sol|fumee|incendie|flammes?)\b"),
    ("haute", r"\b(urgente?s?|urgence|haute|feu|fuite)\b"),
    ("basse", r"\b(basse|mineure?s?|cosmetique|non urgent)\b"),
]


@dataclass(frozen=True)
class Route:
    name: str  # aide, clarifier, manuel, donnees, mixte, ticket ou choisir
    equipment_id: str = ""
    want_history: bool = False
    want_tickets: bool = False
    ata: str = ""
    keyword: str = ""


def plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c)).replace("’", "'")


def find_equipment(text: str) -> str:
    match = EQUIPMENT.search(text)
    return f"N{match.group(1).upper()}" if match else ""


def guess_priority(text: str) -> str:
    clean = plain(text)
    if re.search(r"\bnon urgente?\b", clean):
        return "basse"
    return next((name for name, pattern in _PRIORITIES if re.search(pattern, clean)), "normale")


def ticket_title(text: str) -> str:
    """Retire la formule de demande pour ne garder que le défaut."""
    title = re.sub(
        r"(?i)^.{0,30}?\b(ticket|demande d.intervention|bon de travail|anomalie)s?\b"
        r"(\s+(de\s+)?(priorit[ée]\s+)?(critique|urgente?|haute|normale|basse))?\s*(pour|sur|concernant|:|,)?\s*",
        "", text.strip(),
    )  # fmt: skip
    title = re.sub(r"(?i)^(l'appareil|l'avion)?\s*" + EQUIPMENT.pattern + r"\s*[:,;-]?\s*", "", title)
    title = title.split(". ")[0].strip(" .:;,-")
    title = title or text.strip()
    return (title[:1].upper() + title[1:])[:120]


def route(question: str, has_image: bool = False) -> Route:
    clean, equipment = plain(question).strip(), find_equipment(question)
    ata = _ATA.search(question)
    keyword = next((v for k, v in KEYWORDS.items() if re.search(rf"\b{k}\w*", clean)), "")
    history, manual = bool(_HISTORY.search(clean)), bool(_MANUAL.search(clean))
    details = {"equipment_id": equipment, "ata": ata.group(1) if ata else "", "keyword": keyword}

    if has_image and not _CREATE.search(clean):
        return Route("manuel", equipment)
    if _GREETING.match(clean):
        return Route("aide")
    if _CREATE.search(clean):
        return Route("ticket", equipment)
    if history or _TICKETS.search(clean):
        tickets = bool(_TICKETS.search(clean))
        if history and not equipment:
            return Route("clarifier", want_history=True)
        name = "mixte" if manual and equipment else "donnees"
        return Route(name, want_history=history, want_tickets=tickets, **details)
    if equipment and not manual:
        return Route("choisir", **details)
    words = [w for w in re.findall(r"\w+", clean) if len(w) > 2]
    if len(words) < 2:
        return Route("clarifier")
    return Route("manuel", equipment)
