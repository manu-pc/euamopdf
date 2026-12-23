"""Documento abierto: una lista inmutable de referencias a páginas, con deshacer.

No depende de Qt ni del motor PDF. Editar solo cambia la lista; el PDF se
construye al guardar (ver engine.build).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from .edits import Bookmark, Edit, Protection
from .marks import HeaderFooter, Marks, PageMarks, Watermark, resolve, resolve_all


@dataclass(frozen=True)
class Source:
    """PDF de origen. `path` es la copia privada de la sesión, no el original."""

    id: int
    path: str
    name: str
    password: str = ""


@dataclass(frozen=True)
class PageRef:
    """Página `index` del origen `source`, o página en blanco si `source` es None."""

    source: int | None
    index: int  # en las páginas en blanco, un número que las distingue
    size: tuple[float, float]  # tal como se ve en el origen, en puntos
    rotation: int = 0  # giro añadido, sentido horario
    edits: tuple[Edit, ...] = ()

    @property
    def view_size(self) -> tuple[float, float]:
        w, h = self.size
        return (h, w) if self.rotation % 180 else (w, h)


Pages = tuple[PageRef, ...]
Values = tuple[tuple[tuple[int, str], str], ...]  # ((origen, campo), valor), ordenado


class State(NamedTuple):
    pages: Pages
    marks: Marks = Marks()
    values: Values = ()  # lo rellenado en formularios
    protection: Protection | None = None
    bookmarks: tuple[Bookmark, ...] | None = None  # None: los de los PDF de origen
    clean: bool = False  # quitar metadatos al guardar


@dataclass(frozen=True)
class Content:
    """Todo lo que hace falta para generar un PDF con (parte de) el documento."""

    pages: Pages
    sources: dict[int, Source]
    marks: tuple[PageMarks, ...] = ()  # una entrada por página, o vacío
    values: Values = ()
    protection: Protection | None = field(default=None, repr=False)
    bookmarks: tuple[Bookmark, ...] | None = None
    clean: bool = False

    def subset(self, rows: Iterable[int]) -> Content:
        rows = list(rows)
        return replace(self, pages=tuple(self.pages[r] for r in rows),
                       marks=tuple(self.marks[r] for r in rows) if self.marks else ())


class Document:
    """Las operaciones devuelven las posiciones que deberían quedar seleccionadas."""

    def __init__(self, pages: Iterable[PageRef] = (), protection: Protection | None = None):
        self._state = State(tuple(pages), protection=protection)
        self._saved: State | None = self._state
        self._undo: list[tuple[str, State]] = []
        self._redo: list[tuple[str, State]] = []

    @property
    def pages(self) -> Pages:
        return self._state.pages

    @property
    def marks(self) -> Marks:
        return self._state.marks

    @property
    def protection(self) -> Protection | None:
        return self._state.protection

    @property
    def bookmarks(self) -> tuple[Bookmark, ...] | None:
        return self._state.bookmarks

    @property
    def clean(self) -> bool:
        return self._state.clean

    def set_bookmarks(self, bookmarks: Iterable[Bookmark]) -> None:
        self._set("marcadores", bookmarks=tuple(bookmarks))

    def set_clean(self, clean: bool) -> None:
        self._set("metadatos", clean=clean)

    def source_values(self, source: int | None) -> tuple[tuple[str, str], ...]:
        return tuple((name, v) for (sid, name), v in self._state.values if sid == source)

    def content(self, sources: dict[int, Source]) -> Content:
        return Content(self.pages, sources, tuple(resolve_all(self.marks, len(self.pages))),
                       self._state.values, self.protection, self.bookmarks, self.clean)

    def page_marks(self, row: int) -> PageMarks:
        return resolve(self.marks, row, len(self.pages))

    @property
    def dirty(self) -> bool:
        return self._state != self._saved and bool(self.pages or self._saved)

    @property
    def undo_label(self) -> str | None:
        return self._undo[-1][0] if self._undo else None

    @property
    def redo_label(self) -> str | None:
        return self._redo[-1][0] if self._redo else None

    def mark_saved(self) -> None:
        self._saved = self._state

    def mark_unsaved(self) -> None:
        """Para documentos combinados o convertidos, que no existen en disco."""
        self._saved = None

    def _set(self, label: str, pages: Iterable[PageRef] | None = None, **changes) -> None:
        if pages is not None:
            changes["pages"] = tuple(pages)
        new = self._state._replace(**changes)
        if new == self._state:
            return
        self._undo.append((label, self._state))
        self._redo.clear()
        self._state = new

    def undo(self) -> None:
        if self._undo:
            label, state = self._undo.pop()
            self._redo.append((label, self._state))
            self._state = state

    def redo(self) -> None:
        if self._redo:
            label, state = self._redo.pop()
            self._undo.append((label, self._state))
            self._state = state

    def set_header(self, header: HeaderFooter | None) -> None:
        self._set("encabezado y pie", marks=replace(self.marks, header=header))

    def set_watermark(self, watermark: Watermark | None) -> None:
        self._set("marca de agua", marks=replace(self.marks, watermark=watermark))

    def set_value(self, source: int, name: str, value: str) -> None:
        values = dict(self._state.values)
        values[source, name] = value
        self._set("rellenar campo", values=tuple(sorted(values.items())))

    def set_protection(self, protection: Protection | None) -> None:
        self._set("contraseña", protection=protection)

    def _set_edits(self, row: int, edits: Iterable[Edit], label: str) -> None:
        page = replace(self.pages[row], edits=tuple(edits))
        self._set(label, self.pages[:row] + (page,) + self.pages[row + 1:])

    def add_edit(self, row: int, edit: Edit, label: str = "anotación") -> int:
        self._set_edits(row, (*self.pages[row].edits, edit), label)
        return len(self.pages[row].edits) - 1

    def replace_edits(self, row: int, drop: int | None, new: Iterable[Edit], label: str) -> None:
        """Quita la anotación `drop` y añade `new`, en un solo paso."""
        old = self.pages[row].edits
        self._set_edits(row, (*(e for i, e in enumerate(old) if i != drop), *new), label)

    def add_edits(self, edits: dict[int, Edit], label: str) -> None:
        """Una edición más en cada una de esas páginas, en un solo paso."""
        self._set(label, (replace(p, edits=(*p.edits, edits[i])) if i in edits else p
                          for i, p in enumerate(self.pages)))

    def set_layers(self, layers: dict[int, Edit]) -> None:
        """Capas de texto reconocido, una por página, en un solo paso."""
        self._set("reconocer texto", (
            replace(p, edits=(*(e for e in p.edits if e.kind != "ocr"), layers[i])) if i in layers else p
            for i, p in enumerate(self.pages)))

    def change_edit(self, row: int, i: int, edit: Edit | None) -> None:
        """Sustituye la anotación `i`, o la borra si `edit` es None."""
        old = self.pages[row].edits
        self._set_edits(row, old[:i] + ((edit,) if edit else ()) + old[i + 1:],
                        "cambiar anotación" if edit else "borrar anotación")

    def insert(self, at: int, refs: Iterable[PageRef], label: str = "insertar páginas", **changes) -> list[int]:
        refs = tuple(refs)
        at = max(0, min(at, len(self.pages)))
        self._set(label, self.pages[:at] + refs + self.pages[at:], **changes)
        return list(range(at, at + len(refs)))

    def move(self, rows: Iterable[int], at: int) -> list[int]:
        """Mueve `rows` delante de la página que ahora ocupa la posición `at`."""
        rows = sorted(set(rows))
        chosen = set(rows)
        rest = [p for i, p in enumerate(self.pages) if i not in chosen]
        at -= sum(r < at for r in rows)
        moved = [self.pages[r] for r in rows]
        self._set("mover páginas", rest[:at] + moved + rest[at:])
        return list(range(at, at + len(moved)))

    def delete(self, rows: Iterable[int]) -> list[int]:
        rows = set(rows)
        self._set("eliminar páginas", (p for i, p in enumerate(self.pages) if i not in rows))
        return [min(min(rows), len(self.pages) - 1)] if rows and self.pages else []

    def rotate(self, rows: Iterable[int], degrees: int) -> list[int]:
        rows = set(rows)
        self._set("girar páginas", (
            replace(p, rotation=(p.rotation + degrees) % 360) if i in rows else p
            for i, p in enumerate(self.pages)))
        return sorted(rows)

    def duplicate(self, rows: Iterable[int]) -> list[int]:
        rows = sorted(set(rows))
        if not rows:
            return []
        return self.insert(rows[-1] + 1, [self.pages[r] for r in rows], "duplicar páginas")


def parse_ranges(text: str, count: int) -> list[list[int]]:
    """'1-3, 5, 8-' -> [[0,1,2],[4],[7,...]]. Lanza ValueError con un mensaje para el usuario."""
    groups = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        a, sep, b = (s.strip() for s in part.partition("-"))
        try:
            first = int(a) if a else 1
            last = (int(b) if b else count) if sep else first
        except ValueError:
            raise ValueError(f"No entiendo el rango «{part}».") from None
        if part == "-":
            raise ValueError("No entiendo el rango «-».")
        if not 1 <= first <= last <= count:
            raise ValueError(f"El rango «{part}» no es válido: hay {count} páginas.")
        groups.append(list(range(first - 1, last)))
    if not groups:
        raise ValueError("Escribe al menos un rango, por ejemplo: 1-3, 5, 8-")
    return groups


def every_n(count: int, n: int) -> list[list[int]]:
    return [list(range(i, min(i + n, count))) for i in range(0, count, n)]
