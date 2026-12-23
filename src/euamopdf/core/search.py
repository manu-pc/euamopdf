"""Buscar texto en todo el documento, sin distinguir mayúsculas ni tildes."""
from __future__ import annotations

import unicodedata
from collections.abc import Sequence

import pymupdf

from . import engine
from .document import PageRef, Source
from .edits import Rect
from .progress import report

_CONTENT = ("retext", "redact", "text", "ocr")
LIMIT = 5000


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text).casefold() if not unicodedata.combining(c))


def _find(page: pymupdf.Page, wanted: str) -> list[tuple[Rect, ...]]:
    """Cada aparición, como un rectángulo por línea en coordenadas de la página vista."""
    compact = wanted.replace(" ", "")
    if compact not in "".join(fold(w[4]) for w in page.get_text("words", sort=False)):
        return []
    text: list[str] = []
    where: list[tuple[int, pymupdf.Rect] | None] = []  # línea y caja de cada letra; None, un espacio
    line_number = 0
    for block in page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        for line in block.get("lines", ()):
            line_number += 1
            for c in (*(c for s in line["spans"] for c in s["chars"]), None):
                if c is None or c["c"].isspace():
                    if text and text[-1] != " ":
                        text.append(" ")
                        where.append(None)
                    continue
                for piece in fold(c["c"]):
                    text.append(piece)
                    where.append((line_number, pymupdf.Rect(c["bbox"])))
    whole, found, at = "".join(text), [], 0
    while (at := whole.find(wanted, at)) >= 0:
        lines: dict[int, pymupdf.Rect] = {}
        for spot in filter(None, where[at:at + len(wanted)]):
            number, box = spot
            lines[number] = lines[number] | box if number in lines else pymupdf.Rect(box)
        found.append(tuple(tuple((r * page.rotation_matrix).normalize()) for r in lines.values()))
        at += len(wanted)
    return found


def search(refs: Sequence[PageRef], sources: dict[int, Source], values: dict[int, tuple],
           text: str) -> list[tuple[int, tuple[Rect, ...]]]:
    """[(fila, rectángulos)] en orden. Incluye lo rellenado en formularios y los cambios sin guardar."""
    wanted = " ".join(fold(text).split())
    if not wanted:
        return []
    result: list[tuple[int, tuple[Rect, ...]]] = []
    for row, ref in enumerate(refs):
        report(row, len(refs))
        edits = tuple(e for e in ref.edits if e.kind in _CONTENT)
        if ref.source is None:
            with pymupdf.open() as blank:
                page = blank.new_page(width=ref.size[0], height=ref.size[1])
                engine._apply_edits(page, edits)
                hits = _find(blank[0], wanted)
        else:
            with engine.edited(sources[ref.source], ref.index, edits, values.get(ref.source, ())) as page:
                hits = _find(page, wanted)
        result += [(row, r) for r in hits]
        if len(result) >= LIMIT:
            break
    return result[:LIMIT]
