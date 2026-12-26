"""Traduction française d'une réponse déjà vérifiée en anglais.

Le texte anglais fait foi. Une phrase traduite n'est gardée que si ses chiffres, fractions, négations et
références sont intacts ; sinon, la phrase anglaise reste telle quelle.
"""

from __future__ import annotations

import re
from collections import Counter

from maintidoc.agent.citations import split_answer

PROMPT = """Translate these aircraft maintenance sentences from English into French, for a technician.
Keep the numbering, values, units, references and warnings unchanged. Translate every sentence.
{glossary}Output only the numbered French sentences.

{text}"""

GLOSSARY = {
    "insulating matting|insulating mat": "tapis isolant", "matting": "tapis",
    "grounded": "mis à la terre", "grounding": "mise à la terre", "bonding": "métallisation",
    "deadman": "commande homme mort", "defuel|defueling": "vidange du carburant",
    "refueling|refuel": "ravitaillement", "fuel servicing": "avitaillement",
    "single point receptacle": "prise d'avitaillement monopoint", "nozzle": "embout",
    "hose": "tuyau", "wheel well": "logement de train", "landing gear": "train d'atterrissage", "nose": "nez", "tail": "queue",
    "upwind": "du côté d'où vient le vent", "exhaust": "échappement", "screen|strainer": "filtre tamis",
    "center wing": "partie centrale de la voilure", "fuel tank": "réservoir de carburant", "fuel": "carburant",
    "shelter": "abri", "shelter door": "porte de l'abri", "door": "porte", "nitrogen": "azote", "aircrew": "équipage",
    "aft": "en arrière", "forward": "en avant", "torque": "couple de serrage", "torque wrench": "clé dynamométrique",
    "primer": "primaire", "topcoat": "couche de finition", "sealant": "mastic d'étanchéité",
    "coating": "revêtement", "rust": "rouille", "pitting": "corrosion par piqûres", "cleaning compound": "produit nettoyant",
    "abrasive": "abrasif", "plating": "placage électrolytique", "heat treatment": "traitement thermique",
    "gauge|gage": "manomètre ou calibre", "relief valve": "soupape de sûreté", "poppet valve": "soupape à clapet", "pressure vessel": "réservoir sous pression",
    "work center": "atelier", "fire extinguisher": "extincteur", "spill": "déversement", "leak": "fuite",
    "ram air turbine": "turbine à air dynamique (RAT)", "drain": "purge", "dessicant|desiccant": "dessiccant",
    "technical order": "ordre technique (TO)", "ground crew|servicing crew": "équipe au sol",
}  # fmt: skip

# Un mot anglais de gauche impose un mot français de droite.
_MUST_KEEP = [
    (r"\b(not|never|no|none|cannot|without|nor|prohibited|forbidden)\b",
     r"\b(ne|non|pas|jamais|aucune?|sans|ni|interdit\w*|prohib\w*)\b|\bn['’]"),
    (r"\b(half|one-half)\b", r"moitié|demi|mi-"), (r"\b(third|thirds)\b", r"tiers|troisième"),
    (r"\bquarters?\b", r"quart|trimestr"), (r"\btwice|double\b", r"deux|doubl"),
    (r"\bunless\b", r"sauf|à moins|sinon"), (r"\bbefore|prior to\b", r"avant|préalable"), (r"\bafter\b", r"après|une fois"),
    (r"\b(maximum|exceed|more than)\b", r"max|dépass|excéd|plus"), (r"\b(minimum|at least)\b", r"min|au moins"),
    (r"\bnose\b", r"\bnez\b"), (r"\btail\b", r"queue|empennage"), (r"\bfuselage\b", r"fuselage"),
    (r"\bwings?\b", r"\bailes?\b|voilure"), (r"\bleft\b", r"gauche"), (r"\bright (?:side|wing|engine|hand)\b", r"droit"),
    (r"\bopen(?:ed|ing)?\b", r"ouv"), (r"\bclosed?\b|\bclosing\b", r"ferm"), (r"\bbelow\b", r"dessous|inférieur|moins"),
    (r"\bfuel\b", r"carburant|avitaill|essence|kéros"), (r"\boil\b", r"huile"), (r"\bwater\b", r"\beaux?\b|aqueu"),
    (r"\boxygen\b", r"oxyg"), (r"\bnitrogen\b", r"azote|nitrog"), (r"\bshelters?\b", r"abri"), (r"\bdoors?\b", r"\bportes?\b(?!-)"),
    (r"\babove\b", r"dessus|supérieur|plus|delà"), (r"\bupwind\b", r"vent"), (r"\bin excess of\b", r"supérieur|plus|dépass|delà"),
]  # fmt: skip
# Contraires : le français ne peut pas contenir l'un quand l'anglais ne contient que l'autre.
_OPPOSITES = [
    (r"\bopen", r"ouv(?:r|er)", r"\bclos|\bshut", r"\b(?:re)?ferm"),
    (r"\bstart|\bbegin", r"démarr", r"\bstop|\bshut|\bceas", r"arrêt"),
    (r"\bleft\b", r"gauche", r"\bright\b", r"droit"),
    (r"\babove\b|\bover\b", r"au-dessus", r"\bbelow\b|\bunder", r"au-dessous|en dessous"),
    (r"\bincreas", r"augment", r"\b(?:de|re)creas|\breduc", r"diminu|rédui"),
    (r"(?<!dis)\bconnect", r"\bconnect|\braccord", r"\bdisconnect", r"déconnect|débranch"),
]
_VALUE = re.compile(r"\d+(?:[.,\u202f\u00a0 ]\d+)*")
_CODE = re.compile(r"\b(?=[\w-]*\d)(?=[\w-]*[A-Z])[\w-]{3,}\b")


def faithful(english: str, french: str) -> bool:
    """Contrôle ce qu'une mauvaise traduction peut rendre dangereux."""
    values = [Counter(re.sub(r"\D", "", v) for v in _VALUE.findall(text)) for text in (english, french)]
    if not french.strip() or values[0] != values[1]:
        return False
    if any(code not in french for code in _CODE.findall(english)):
        return False
    for first_en, first_fr, second_en, second_fr in _OPPOSITES:
        for said, other_en, other_fr in ((first_en, second_en, second_fr), (second_en, first_en, first_fr)):
            here = re.search(said, english, re.I) and not re.search(other_en, english, re.I)
            if here and re.search(other_fr, french, re.I):
                return False
    return all(re.search(b, french, re.I) for a, b in _MUST_KEEP if re.search(a, english, re.I))


def build_prompt(texts: list[str]) -> str:
    joined = " ".join(texts)
    used = [
        f"- {pattern.split('|')[0]} = {french}"
        for pattern, french in GLOSSARY.items() if re.search(rf"\b(?:{pattern})s?\b", joined, re.I)
    ]
    glossary = "Use these terms:\n" + "\n".join(used) + "\n" if used else ""
    return PROMPT.format(glossary=glossary, text="\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1)))


def read_reply(texts: list[str], reply: str) -> list[str]:
    """Une phrase manquante ou infidèle est remplacée par l'anglais."""
    found = {int(n): text.strip() for n, text in re.findall(r"^\s*(\d{1,2})[.)]\s*(.+)$", reply, re.MULTILINE)}
    return [found[i] if i in found and faithful(t, found[i]) else t for i, t in enumerate(texts, 1)]


async def translate_answer(answer: str, llm_ask) -> tuple[str, int]:
    """Rend la réponse traduite et le nombre de phrases laissées en anglais."""
    pieces = split_answer(answer)
    texts = [p.text for line in pieces for p in line.parts]
    french = read_reply(texts, await llm_ask(build_prompt(texts)))
    kept = sum(a == b for a, b in zip(texts, french, strict=True))
    queue = iter(french)
    lines = []
    for line in pieces:
        done = []
        for part in line.parts:
            text = next(queue)
            done.append(f"{text.rstrip(' .')} [{', '.join(map(str, part.sources))}]." if part.sources else text)
        lines.append(f"{line.marker} {' '.join(done)}".strip())
    return "\n".join(lines), kept
