"""Documento abierto: una lista inmutable de referencias a páginas, con deshacer.

No depende de Qt ni del motor PDF. Editar solo cambia la lista; el PDF se
construye al guardar (ver engine.build).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace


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
    index: int
    size: tuple[float, float]  # tal como se ve en el origen, en puntos
    rotation: int = 0  # giro añadido, sentido horario

    @property
    def view_size(self) -> tuple[float, float]:
        w, h = self.size
        return (h, w) if self.rotation % 180 else (w, h)


Pages = tuple[PageRef, ...]


class Document:
    """Las operaciones devuelven las posiciones que deberían quedar seleccionadas."""

    def __init__(self, pages: Iterable[PageRef] = ()):
        self._pages: Pages = tuple(pages)
        self._saved: Pages = self._pages
        self._undo: list[tuple[str, Pages]] = []
        self._redo: list[tuple[str, Pages]] = []

    @property
    def pages(self) -> Pages:
        return self._pages

    @property
    def dirty(self) -> bool:
        return self._pages != self._saved

    @property
    def undo_label(self) -> str | None:
        return self._undo[-1][0] if self._undo else None

    @property
    def redo_label(self) -> str | None:
        return self._redo[-1][0] if self._redo else None

    def mark_saved(self) -> None:
        self._saved = self._pages

    def mark_unsaved(self) -> None:
        """Para documentos recién combinados, que no existen en disco."""
        self._saved = ()

    def _set(self, label: str, pages: Iterable[PageRef]) -> None:
        new = tuple(pages)
        if new == self._pages:
            return
        self._undo.append((label, self._pages))
        self._redo.clear()
        self._pages = new

    def undo(self) -> None:
        if self._undo:
            label, pages = self._undo.pop()
            self._redo.append((label, self._pages))
            self._pages = pages

    def redo(self) -> None:
        if self._redo:
            label, pages = self._redo.pop()
            self._undo.append((label, self._pages))
            self._pages = pages

    def insert(self, at: int, refs: Iterable[PageRef], label: str = "insertar páginas") -> list[int]:
        refs = tuple(refs)
        at = max(0, min(at, len(self._pages)))
        self._set(label, self._pages[:at] + refs + self._pages[at:])
        return list(range(at, at + len(refs)))

    def move(self, rows: Iterable[int], at: int) -> list[int]:
        """Mueve `rows` delante de la página que ahora ocupa la posición `at`."""
        rows = sorted(set(rows))
        chosen = set(rows)
        rest = [p for i, p in enumerate(self._pages) if i not in chosen]
        at -= sum(r < at for r in rows)
        moved = [self._pages[r] for r in rows]
        self._set("mover páginas", rest[:at] + moved + rest[at:])
        return list(range(at, at + len(moved)))

    def delete(self, rows: Iterable[int]) -> list[int]:
        rows = set(rows)
        self._set("eliminar páginas", (p for i, p in enumerate(self._pages) if i not in rows))
        return [min(min(rows), len(self._pages) - 1)] if rows and self._pages else []

    def rotate(self, rows: Iterable[int], degrees: int) -> list[int]:
        rows = set(rows)
        self._set("girar páginas", (
            replace(p, rotation=(p.rotation + degrees) % 360) if i in rows else p
            for i, p in enumerate(self._pages)))
        return sorted(rows)

    def duplicate(self, rows: Iterable[int]) -> list[int]:
        rows = sorted(set(rows))
        if not rows:
            return []
        return self.insert(rows[-1] + 1, [self._pages[r] for r in rows], "duplicar páginas")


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
