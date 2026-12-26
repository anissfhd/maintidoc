"""Vecteurs creux BM25 : indispensables pour les codes, références de pièces et numéros de manuel."""

from __future__ import annotations

import re
import unicodedata
import zlib
from collections import Counter

_K1, _B, _AVERAGE = 1.2, 0.75, 130.0
_TOKEN = re.compile(r"[a-z0-9]+(?:[-./][a-z0-9]+)*")
_STOP = frozenset(
    """a an and are as at be by for from has in is it its of on or shall that the this to was were will with
    au aux avec ce ces cette dans de des du elle en est et il ils je la le les leur mais ne nous on ou par pas pour
    qu que quel quelle quels quelles qui sa se ses son sont sur un une vous faut comment doit""".split()
)


def tokens(text: str) -> list[str]:
    text = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    output = []
    for token in _TOKEN.findall(text):
        if token in _STOP or len(token) < 2 and not token.isdigit():
            continue
        output.append(_stem(token))
        if any(c in token for c in "-./"):  # « 00-25-172 » reste trouvable par ses parties
            output += [_stem(part) for part in re.split(r"[-./]", token) if len(part) > 1]
    return output


def _stem(token: str) -> str:
    if token.isalpha() and len(token) > 4:
        for suffix in ("ing", "ed", "es", "s"):
            if token.endswith(suffix) and len(token) - len(suffix) >= 4:
                return token[: -len(suffix)]
    return token


def _index(token: str) -> int:
    return zlib.crc32(token.encode())


def document_vector(text: str) -> tuple[list[int], list[float]]:
    words = tokens(text)
    norm = _K1 * (1 - _B + _B * len(words) / _AVERAGE)
    weights: dict[int, float] = {}
    for word, count in Counter(words).items():
        key = _index(word)
        weights[key] = weights.get(key, 0.0) + count * (_K1 + 1) / (count + norm)
    return list(weights), list(weights.values())


def query_vector(text: str) -> tuple[list[int], list[float]]:
    indexes = sorted({_index(word) for word in tokens(text)})
    return indexes, [1.0] * len(indexes)
