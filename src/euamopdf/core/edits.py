"""Anotaciones, textos y firmas añadidos sobre una página.

Las coordenadas son las de la página tal como se ve en su PDF de origen, en puntos
y con el origen arriba a la izquierda. El giro añadido en la app no las cambia.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

Rect = tuple[float, float, float, float]
Point = tuple[float, float]

TEXT_MARKS = ("highlight", "underline", "strikeout")
NOTE_SIZE = 20.0


@dataclass(frozen=True)
class Edit:
    # Añadidos: uno de TEXT_MARKS, "note", "text", "ink", "image", "link", "field" (campo de
    # formulario) u "ocr" (capa de texto invisible: página `page[1]` del PDF `path`).
    # Cambios sobre lo que ya había: "retext" (línea), "reimage" (imagen), "redact" (censura)
    # y "unlink" (enlace quitado).
    kind: str
    rects: tuple[Rect, ...] = ()  # varias líneas en TEXT_MARKS; una caja en los demás
    color: str = "#000000"
    text: str = ""
    size: float = 0  # cuerpo del texto o grosor del trazo
    turn: int = 0  # giro con el que se veía la página al crearlo, para que quede derecho
    strokes: tuple[tuple[Point, ...], ...] = ()
    path: str = ""  # imagen, en la carpeta de la sesión
    old: str = ""  # retext: texto original de la línea
    origin: Rect | None = None  # reimage: dónde estaba la imagen; sin `rects`, se elimina
    field: Field | None = None  # field: sus propiedades; el sitio va en `rects`
    page: tuple[int | None, int] | None = None  # link: página de destino; si no, la dirección va en `text`

    @property
    def visible(self) -> bool:
        """Se puede señalar en la página (una imagen eliminada, no)."""
        return bool(self.strokes or self.rects) and self.kind not in ("unlink", "ocr")

    @property
    def movable(self) -> bool:
        return self.kind != "retext"

    @property
    def box(self) -> Rect:
        if self.kind == "ink":
            xs, ys = zip(*(p for s in self.strokes for p in s))
            m = self.size
            return min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m
        x0, y0, x1, y1 = zip(*self.rects)
        return min(x0), min(y0), max(x1), max(y1)

    def moved(self, dx: float, dy: float) -> Edit:
        return replace(self, rects=tuple((a + dx, b + dy, c + dx, d + dy) for a, b, c, d in self.rects),
                       strokes=tuple(tuple((x + dx, y + dy) for x, y in s) for s in self.strokes))


@dataclass(frozen=True)
class Protection:
    """Con `owner` vacío, quien abre el PDF puede hacer cualquier cosa con él."""

    user: str = ""
    owner: str = ""
    can_print: bool = True
    can_copy: bool = True
    can_modify: bool = True


@dataclass(frozen=True)
class Field:
    """Campo de formulario en una página."""

    name: str
    kind: str  # "text", "check", "radio", "combo" o "list"
    rect: Rect
    value: str
    on: str = ""  # valor que significa «marcado» en casillas y opciones
    choices: tuple[tuple[str, str], ...] = ()  # (valor, texto visible)
    multiline: bool = False
    password: bool = False
    editable: bool = False  # desplegable que admite otros valores
    max_length: int = 0


@dataclass(frozen=True)
class TextLine:
    rect: Rect
    text: str
    size: float
    color: str


@dataclass(frozen=True)
class Link:
    rect: Rect
    uri: str = ""
    page: int = -1  # página del mismo PDF


@dataclass(frozen=True)
class Bookmark:
    level: int
    title: str
    page: tuple[int | None, int]  # (origen, índice): sigue a la página aunque se mueva
    top: float | None = None


@dataclass(frozen=True)
class PageInfo:
    words: tuple[tuple[float, float, float, float, str, int], ...]  # caja, palabra, nº de línea
    fields: tuple[Field, ...]
    notes: tuple[tuple[Rect, str], ...]  # comentarios que ya traía el PDF
    lines: tuple[TextLine, ...] = ()
    images: tuple[Rect, ...] = ()
    links: tuple[Link, ...] = ()


def to_screen(size: Point, turn: int, p: Point) -> Point:
    """De coordenadas de origen a la página vista con `turn` grados de giro horario."""
    (w, h), (x, y) = size, p
    return {0: (x, y), 90: (h - y, x), 180: (w - x, h - y), 270: (y, w - x)}[turn % 360]


def from_screen(size: Point, turn: int, p: Point) -> Point:
    (w, h), (x, y) = size, p
    return {0: (x, y), 90: (y, h - x), 180: (w - x, h - y), 270: (w - y, x)}[turn % 360]


def turn_rect(convert, size: Point, turn: int, r: Rect) -> Rect:
    (a, b), (c, d) = convert(size, turn, r[:2]), convert(size, turn, r[2:])
    return min(a, c), min(b, d), max(a, c), max(b, d)


def select_words(words, start: Point, end: Point) -> list[int]:
    """Índices de las palabras entre dos puntos, en orden de lectura."""
    if not words:
        return []

    def nearest(p: Point) -> int:
        def distance(i: int) -> float:
            x0, y0, x1, y1 = words[i][:4]
            dx, dy = max(x0 - p[0], 0, p[0] - x1), max(y0 - p[1], 0, p[1] - y1)
            return dx + 4 * dy  # la línea pesa más que la distancia dentro de ella
        return min(range(len(words)), key=distance)
    a, b = sorted((nearest(start), nearest(end)))
    return list(range(a, b + 1))


def line_rects(words, chosen: list[int]) -> tuple[Rect, ...]:
    lines: dict[int, Rect] = {}
    for i in chosen:
        x0, y0, x1, y1, _, line = words[i]
        a = lines.get(line, (x0, y0, x1, y1))
        lines[line] = min(a[0], x0), min(a[1], y0), max(a[2], x1), max(a[3], y1)
    return tuple(lines.values())


def words_text(words, chosen: list[int]) -> str:
    out, last = "", None
    for i in chosen:
        *_, word, line = words[i]
        out += ("" if last is None else " " if line == last else "\n") + word
        last = line
    return out
