"""Encabezado, pie, numeración y marca de agua.

Son propiedades del documento, no de cada página: al reordenar, los números se
recalculan solos. Se dibujan en el PDF al guardar o exportar.
"""
from __future__ import annotations

from dataclasses import dataclass

SLOTS = ("top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right")
STYLES = ("1", "i", "I")


@dataclass(frozen=True)
class HeaderFooter:
    texts: tuple[str, str, str, str, str, str] = ("", "", "", "", "{n}", "")  # orden de SLOTS
    size: float = 10
    margin: float = 28  # puntos hasta el borde
    style: str = "1"
    start: int = 1  # número de la primera página numerada
    skip: int = 0  # páginas iniciales sin encabezado ni pie
    color: str = "#000000"


@dataclass(frozen=True)
class Watermark:
    text: str
    opacity: float = 0.15
    color: str = "#c00000"
    diagonal: bool = True


@dataclass(frozen=True)
class Marks:
    header: HeaderFooter | None = None
    watermark: Watermark | None = None


# Lo que se dibuja en una página concreta: tuplas simples, comparables y serializables.
#   ("text", texto, hueco, tamaño, margen, color) | ("watermark", texto, opacidad, color, diagonal)
PageMarks = tuple[tuple, ...]


def roman(n: int) -> str:
    out = ""
    for value, digits in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
                          (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= value:
            out, n = out + digits, n - value
    return out


def _number(n: int, style: str) -> str:
    if style == "1" or not 0 < n < 4000:
        return str(n)
    return roman(n) if style == "I" else roman(n).lower()


def resolve(marks: Marks, row: int, count: int) -> PageMarks:
    result: list[tuple] = []
    w, h = marks.watermark, marks.header
    if w and w.text.strip():
        result.append(("watermark", w.text.strip(), w.opacity, w.color, w.diagonal))
    if h and row >= h.skip:
        n = _number(h.start + row - h.skip, h.style)
        total = _number(h.start + count - h.skip - 1, h.style)
        for slot, text in zip(SLOTS, h.texts):
            text = text.replace("{n}", n).replace("{total}", total).strip()
            if text:
                result.append(("text", text, slot, h.size, h.margin, h.color))
    return tuple(result)


def resolve_all(marks: Marks, count: int) -> list[PageMarks]:
    return [resolve(marks, i, count) for i in range(count)]
