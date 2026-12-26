"""Extraction multimodale d'un PDF : texte, tableaux, figures et OCR des pages numérisées."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache

import pymupdf
from PIL import Image

MIN_TEXT = 60  # caractères sous lesquels une page est considérée comme numérisée
MAX_CHUNK = 1100
OVERLAP = 180

# Titre numéroté : « 3.1.1 Preventive Maintenance. Aluminum… » donne « 3.1.1 Preventive Maintenance ».
_SECTION = re.compile(r"^((?:CHAPTER\s+\d+|SECTION\s+[IVX]+|\d{1,2}(?:\.\d{1,3}){1,4})\.?\s+[A-Z][^.]{2,100})(?:\.|$)")
# Une légende commence une ligne ; « see Table 3-1 » au milieu d'une phrase n'en est pas une.
_CAPTION = re.compile(r"(?m)^(?:Figure|FIGURE|Fig\.)\s+[A-Z]?\d+(?:[-–.]\d+)*\.?\s+[A-Z][^\n]{2,140}")
_TABLE_CAPTION = re.compile(r"(?m)^(?:Table|TABLE)\s+[A-Z]?\d+(?:[-–.]\d+)*\.?\s+[A-Z][^\n]{2,140}")
_LEADERS = re.compile(r"(?:\.\s?){6,}")


@dataclass
class Chunk:
    page: int
    kind: str  # texte, tableau ou ocr
    text: str
    section: str = ""


@dataclass
class Figure:
    page: int
    bbox: tuple[float, float, float, float]
    caption: str
    image: Image.Image


@dataclass
class PageContent:
    number: int
    chunks: list[Chunk] = field(default_factory=list)
    figures: list[Figure] = field(default_factory=list)
    ocr: bool = False


@lru_cache(maxsize=1)
def _ocr_engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=4, inter_op_num_threads=1, use_cls=False)


def ocr_image(image: Image.Image) -> str:
    import numpy as np

    result, _ = _ocr_engine()(np.asarray(image.convert("RGB")), use_cls=False)
    if not result:
        return ""
    # Ordre de lecture : de haut en bas, puis de gauche à droite.
    lines = sorted(result, key=lambda r: (round(r[0][0][1] / 12), r[0][0][0]))
    return "\n".join(r[1] for r in lines if float(r[2]) > 0.5)


def render(page: pymupdf.Page, dpi: int, clip: pymupdf.Rect | None = None) -> Image.Image:
    pixmap = page.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def _running_headers(document: pymupdf.Document) -> set[str]:
    """Lignes répétées en haut ou en bas des pages (numéro du manuel, date) : du bruit pour l'index."""
    counts: Counter[str] = Counter()
    step = max(1, len(document) // 40)
    sampled = range(0, len(document), step)
    for number in sampled:
        lines = [ln.strip() for ln in document[number].get_text().splitlines() if ln.strip()]
        counts.update(set(lines[:3] + lines[-3:]))
    return {line for line, n in counts.items() if n >= max(3, len(sampled) * 0.25) and len(line) < 80}


def join_lines(lines: list[str]) -> str:
    """Recolle un paragraphe et les mots coupés en fin de ligne (« magne- » + « sium »)."""
    text = ""
    for line in lines:
        if text.endswith("-") and line[:1].islower():
            text = text[:-1] + line
        else:
            text = f"{text} {line}" if text else line
    return text


_ITEM = re.compile(r"^(?:\d{1,2}\.|[a-z]\.|\(\d{1,2}\)|NOTE$|WARNING$|CAUTION$)")


def column_blocks(page: pymupdf.Page) -> list[tuple] | None:
    """Relit colonne par colonne une page dont le PDF alterne les lignes de gauche et de droite.

    Rend None si l'ordre natif est déjà bon : c'est le cas de la plupart des manuels.
    """
    middle, lines = page.rect.width / 2, []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = " ".join("".join(span["text"] for span in line["spans"]).split())
            if text:
                x0, y0, x1, y1 = line["bbox"]
                side = "g" if x1 < middle + 6 else "d" if x0 > middle - 6 else "p"
                lines.append((side, x0, y0, x1, y1, text))
    sides = [line[0] for line in lines if line[0] != "p"]
    left, right = sides.count("g"), sides.count("d")
    switches = sum(a != b for a, b in zip(sides, sides[1:], strict=False))
    if min(left, right) < 8 or switches < 8 or len(lines) - len(sides) > 0.3 * len(lines):
        return None
    for side in "gd":  # de la prose, pas les cellules d'un tableau
        widths = sorted(line[3] - line[1] for line in lines if line[0] == side)
        if widths[len(widths) * 2 // 3] < 0.27 * page.rect.width:
            return None
    ordered, band = [], []
    for line in [*sorted(lines, key=lambda item: item[2]), None]:
        if line is None or line[0] == "p":  # une ligne pleine largeur sépare deux zones
            ordered += sorted(band, key=lambda item: (item[0] != "g", round(item[2] / 3), item[1]))
            band = []
            ordered += [line] if line else []
        else:
            band.append(line)
    blocks: list[list] = []
    previous = None
    for line in ordered:
        side, x0, y0, x1, y1, text = line
        same = previous and side == previous[0]
        marker = same and _ITEM.fullmatch(previous[5]) and abs(y0 - previous[2]) < 4  # « a. » isolé
        near = same and -2 < y0 - previous[4] < 0.6 * (y1 - y0)
        if marker or (near and not _ITEM.match(text)):
            box = blocks[-1]
            box[:4] = [min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1)]
            box[4] += f"{' ' if marker else chr(10)}{text}"
        else:
            blocks.append([x0, y0, x1, y1, text])
        previous = line
    return [(*block, i, 0) for i, block in enumerate(blocks)]


def is_toc(text: str) -> bool:
    """Un sommaire contient tous les mots-clés mais aucune réponse : on l'écarte."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return len(lines) >= 5 and sum(bool(_LEADERS.search(ln)) for ln in lines) / len(lines) > 0.25


def split_text(paragraphs: list[tuple[str, str]], page: int, kind: str) -> list[Chunk]:
    """Regroupe des paragraphes (section, texte) en passages, avec recouvrement."""
    chunks: list[Chunk] = []
    buffer, section = "", ""
    for title, paragraph in paragraphs:
        pieces = [paragraph[i : i + MAX_CHUNK] for i in range(0, len(paragraph), MAX_CHUNK)]
        for piece in pieces:
            too_long = len(buffer) + len(piece) + 1 > MAX_CHUNK
            new_section = title != section and len(buffer) > 350
            if buffer and (too_long or new_section):
                chunks.append(Chunk(page, kind, buffer.strip(), section))
                tail = buffer[-OVERLAP:]
                buffer = "" if new_section else tail[tail.find(" ") + 1 :] + "\n"
            section = title
            buffer += piece + "\n"
    if len(buffer.strip()) >= 25:
        chunks.append(Chunk(page, kind, buffer.strip(), section))
    return chunks


def _table_region(page: pymupdf.Page, blocks: list, caption_block) -> pymupdf.Rect:
    """Zone d'un tableau : de sa légende jusqu'au prochain titre numéroté, sur une colonne ou deux."""
    box = pymupdf.Rect(caption_block[:4])
    middle = page.rect.width / 2
    if abs((box.x0 + box.x1) / 2 - middle) < 60:
        left, right = 0.0, page.rect.width
    else:
        left, right = (0.0, middle) if box.x1 < middle + 20 else (middle, page.rect.width)
    bottom = page.rect.height * 0.94
    for block in blocks:
        below = block[1] > box.y1 + 5 and block[0] < right and block[2] > left
        if below and _SECTION.match(join_lines([ln.strip() for ln in block[4].splitlines() if ln.strip()])):
            bottom = min(bottom, block[1] - 1)
    return pymupdf.Rect(left, box.y0 - 1, right, bottom)


def _table_to_text(page: pymupdf.Page, region: pymupdf.Rect) -> str:
    """Reconstruit lignes et colonnes d'après la position des mots.

    Ces manuels composent leurs tableaux sans filets : la détection par traits n'y voit rien.
    """
    words = sorted(page.get_text("words", clip=region), key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows: list[list[tuple]] = []
    for word in words:
        middle = (word[1] + word[3]) / 2
        if rows and abs(middle - (rows[-1][0][1] + rows[-1][0][3]) / 2) < 4:
            rows[-1].append(word)
        else:
            rows.append([word])
    lines, multiple = [], 0
    for row in rows:
        row.sort(key=lambda w: w[0])
        text = row[0][4]
        for previous, word in zip(row, row[1:], strict=False):
            text += (" | " if word[0] - previous[2] > 9 else " ") + word[4]
        multiple += " | " in text
        lines.append(text)
    return "\n".join(lines) if multiple >= 3 and multiple >= 0.3 * len(lines) else ""


def _split_table(text: str) -> list[str]:
    """Découpe un long tableau en répétant sa légende et son en-tête dans chaque partie."""
    if len(text) <= MAX_CHUNK * 1.4:
        return [text]
    lines = text.splitlines()
    head = lines[:2]
    parts, current = [], list(head)
    for line in lines[len(head) :]:
        if sum(map(len, current)) + len(line) > MAX_CHUNK and len(current) > len(head):
            parts.append("\n".join(current))
            current = list(head)
        current.append(line[:MAX_CHUNK])
    parts.append("\n".join(current))
    return parts


def _figure_boxes(page: pymupdf.Page) -> list[pymupdf.Rect]:
    area = page.rect.get_area()
    boxes = [pymupdf.Rect(i["bbox"]) & page.rect for i in page.get_image_info()]
    boxes = [b for b in boxes if 0.03 * area < b.get_area() < 0.92 * area]
    if not boxes:
        drawings = page.get_drawings()
        if 8 <= len(drawings) <= 6000:
            clusters = page.cluster_drawings(drawings=drawings, x_tolerance=6, y_tolerance=6)
            boxes = [c for c in clusters if 0.06 * area < c.get_area() < 0.92 * area]
    boxes.sort(key=lambda b: -b.get_area())
    kept: list[pymupdf.Rect] = []
    for box in boxes:
        if not any((box & other).get_area() > 0.6 * box.get_area() for other in kept):
            kept.append(box)
    return kept[:4]


def read_page(document: pymupdf.Document, index: int, headers: set[str], section: str) -> tuple[PageContent, str]:
    page = document[index]
    number = index + 1
    content = PageContent(number)
    # L'ordre natif du PDF respecte en général les deux colonnes ; un tri par position les mélangerait.
    blocks = [b for b in page.get_text("blocks") if b[6] == 0]
    raw = "\n".join(b[4] for b in blocks)
    if len(raw.strip()) >= MIN_TEXT and not _TABLE_CAPTION.search(raw) and (columns := column_blocks(page)):
        blocks = columns
        raw = "\n".join(b[4] for b in blocks)

    if len(raw.strip()) < MIN_TEXT:
        if not page.get_image_info():  # page volontairement vide
            return content, section
        text = ocr_image(render(page, 120))
        content.ocr = bool(text)
        if text:
            if match := _CAPTION.search(text):
                content.figures.append(Figure(number, tuple(page.rect), match.group(0), render(page, 80)))
            content.chunks = split_text([(section, text)], number, "ocr")
        return content, section

    captions = [" ".join(m.group(0).split()) for m in _CAPTION.finditer(raw)]
    table_caption = _TABLE_CAPTION.search(raw)

    table_boxes: list[pymupdf.Rect] = []
    if table_caption and not is_toc(raw):
        for block in blocks:
            if _TABLE_CAPTION.match(block[4]):
                region = _table_region(page, blocks, block)
                if text := _table_to_text(page, region):
                    table_boxes.append(region)
                    content.chunks += [Chunk(number, "tableau", part, section) for part in _split_table(text)]

    if not is_toc(raw):
        paragraphs: list[tuple[str, str]] = []
        for block in blocks:
            box = pymupdf.Rect(block[:4])
            if any((box & t).get_area() > 0.6 * box.get_area() for t in table_boxes):
                continue
            lines = [" ".join(ln.split()) for ln in block[4].splitlines()]
            lines = [ln for ln in lines if ln and ln not in headers]
            if not lines:
                continue
            paragraph = join_lines(lines)
            if title := _SECTION.match(paragraph):
                section = " ".join(title.group(1).split())
            paragraphs.append((section, paragraph))
        content.chunks += split_text(paragraphs, number, "texte")

    if captions and not is_toc(raw):
        boxes = _figure_boxes(page) or [page.rect]
        for position, box in enumerate(boxes):
            caption = captions[min(position, len(captions) - 1)]
            content.figures.append(Figure(number, tuple(box), caption, render(page, 90, box)))
    return content, section


def read_pdf(path) -> Iterator[PageContent]:
    with pymupdf.open(path) as document:
        headers = _running_headers(document)
        section = ""
        for index in range(len(document)):
            content, section = read_page(document, index, headers, section)
            yield content
