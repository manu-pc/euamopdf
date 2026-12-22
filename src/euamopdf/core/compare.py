"""Comparar dos PDF: genera un informe con las páginas enfrentadas y los cambios marcados."""
from __future__ import annotations

import difflib
import os
import tempfile
from collections import Counter
from dataclasses import dataclass, replace

import pymupdf

from . import engine
from .document import Content, Source
from .engine import atomic_output, compose
from .progress import report

RED, GREEN, BLUE = (0.9, 0.1, 0.1), (0.1, 0.65, 0.2), (0.2, 0.4, 0.95)
GAP, HEAD = 12.0, 18.0


@dataclass(frozen=True)
class Change:
    """Una página del informe. `a` y `b` son las páginas de cada PDF; None si falta."""

    a: int | None
    b: int | None
    removed: int = 0  # palabras
    added: int = 0
    look: bool = False  # mismo texto, distinto aspecto

    @property
    def equal(self) -> bool:
        return None not in (self.a, self.b) and not (self.removed or self.added or self.look)


class _Page:
    def __init__(self, page: pymupdf.Page):
        self.words = page.get_text("words")
        self.tokens = [w[4] for w in self.words]
        self.bag = Counter(self.tokens)
        self.size = tuple(round(x) for x in page.rect.br)
        self._page = page
        self._small = None

    @property
    def small(self):
        """Miniatura en grises de 48x48, para emparejar páginas sin texto."""
        import numpy as np

        if self._small is None:
            r = self._page.rect
            pix = self._page.get_pixmap(matrix=pymupdf.Matrix(48 / r.width, 48 / r.height), colorspace=pymupdf.csGRAY)
            im = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width].astype(int)
            self._small = np.pad(im, ((0, 2), (0, 2)), constant_values=255)[:48, :48]
        return self._small

    def like(self, other: _Page) -> float:
        total = len(self.tokens) + len(other.tokens)
        if total < 10:
            return max(0.0, 1 - abs(self.small - other.small).mean() / 40)
        return 2 * sum((self.bag & other.bag).values()) / total


def _pairs(a: list[_Page], b: list[_Page]) -> list[tuple[int | None, int | None]]:
    """Empareja las páginas que más se parecen, sin cambiar el orden."""
    def same(x: _Page, y: _Page) -> bool:
        return bool(x.tokens) and x.tokens == y.tokens
    start = 0
    while start < min(len(a), len(b)) and same(a[start], b[start]):
        start += 1
    end = 0
    while end < min(len(a), len(b)) - start and same(a[-1 - end], b[-1 - end]):
        end += 1
    n, m = len(a) - start - end, len(b) - start - end
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    likes = {}
    for i in range(n - 1, -1, -1):
        report(n - i, 3 * n)
        for j in range(m - 1, -1, -1):
            k = likes[i, j] = a[start + i].like(b[start + j])
            best[i][j] = max(best[i + 1][j], best[i][j + 1], best[i + 1][j + 1] + k if k > 0.3 else 0)
    out: list[tuple[int | None, int | None]] = [(i, i) for i in range(start)]
    i = j = 0
    while i < n or j < m:
        if i < n and j < m and likes[i, j] > 0.3 and best[i][j] == best[i + 1][j + 1] + likes[i, j]:
            out.append((start + i, start + j))
            i, j = i + 1, j + 1
        elif j == m or (i < n and best[i][j] == best[i + 1][j]):
            out.append((start + i, None))
            i += 1
        else:
            out.append((None, start + j))
            j += 1
    return out + [(len(a) - k, len(b) - k) for k in range(end, 0, -1)]


def _word_changes(a: list[_Page], b: list[_Page], pairs) -> tuple[dict[int, list[int]], dict[int, list[int]]]:
    """Palabras quitadas y añadidas en cada página. Entre páginas idénticas se compara de
    corrido, para que el texto que solo salta de página no cuente como cambio."""
    gone: dict[int, list[int]] = {}
    new: dict[int, list[int]] = {}
    left: list[tuple[int, int, str]] = []
    right: list[tuple[int, int, str]] = []

    def flush() -> None:
        x, y = [w[2] for w in left], [w[2] for w in right]
        match = difflib.SequenceMatcher(None, x, y, autojunk=len(x) * len(y) > 25_000_000)
        for tag, i1, i2, j1, j2 in match.get_opcodes():
            if tag != "equal":
                for p, k, _ in left[i1:i2]:
                    gone.setdefault(p, []).append(k)
                for p, k, _ in right[j1:j2]:
                    new.setdefault(p, []).append(k)
        left.clear()
        right.clear()
    for i, j in pairs:
        if i is not None and j is not None and a[i].tokens == b[j].tokens:
            flush()
            continue
        if i is not None:
            left += [(i, k, t) for k, t in enumerate(a[i].tokens)]
        if j is not None:
            right += [(j, k, t) for k, t in enumerate(b[j].tokens)]
    flush()
    return gone, new


def _look(a: pymupdf.Page, b: pymupdf.Page) -> list[pymupdf.Rect]:
    """Zonas que se ven distintas en dos páginas del mismo tamaño."""
    import numpy as np

    cell, dpi = 8, 72
    pics = []
    for page in (a, b):
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        pics.append(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3]
                    .reshape(pix.height, pix.width, 3).astype(int))
    h, w = min(p.shape[0] for p in pics), min(p.shape[1] for p in pics)
    diff = abs(pics[0][:h, :w] - pics[1][:h, :w]).max(axis=2) > 50
    diff = np.pad(diff, ((0, -h % cell), (0, -w % cell)))
    cells = diff.reshape(diff.shape[0] // cell, cell, -1, cell).sum(axis=(1, 3)) >= 4
    boxes = []
    for y, row in enumerate(cells):  # une las celdas contiguas de cada fila
        x = 0
        while x < len(row):
            if row[x]:
                x0 = x
                while x < len(row) and row[x]:
                    x += 1
                boxes.append(pymupdf.Rect(x0 * cell, y * cell, x * cell, (y + 1) * cell))
            x += 1
    return boxes


def _lines(words, chosen: list[int]) -> list[pymupdf.Rect]:
    lines: dict[tuple, pymupdf.Rect] = {}
    last = None
    for k in chosen:  # palabras seguidas de la misma línea, en un solo recuadro
        w = words[k]
        key = lines_key if last == k - 1 and words[last][5:7] == w[5:7] else k
        lines[key] = lines[key] | pymupdf.Rect(w[:4]) if key in lines else pymupdf.Rect(w[:4])
        last, lines_key = k, key
    return list(lines.values())


def _prepare(doc: pymupdf.Document) -> None:
    doc.bake()  # campos y anotaciones también se comparan
    for page in doc:
        page.remove_rotation()


def compare(content: Content, other: Source, out: str, names: tuple[str, str]) -> list[Change]:
    with tempfile.TemporaryDirectory() as work, pymupdf.open() as result:
        path = os.path.join(work, "a.pdf")
        compose(replace(content, protection=None), path)
        with engine._open(path) as da, engine._open(other.path, other.password) as db:
            _prepare(da)
            _prepare(db)
            a, b = [_Page(p) for p in da], [_Page(p) for p in db]
            pairs = _pairs(a, b)
            gone, new = _word_changes(a, b, pairs)
            changes = []
            for n, (i, j) in enumerate(pairs):
                report(len(pairs) + n, 2 * len(pairs))
                left, right = gone.get(i, []), new.get(j, [])
                look = []
                if i is not None and j is not None and not left and not right:
                    look = _look(da[i], db[j]) if a[i].size == b[j].size else [da[i].rect]
                changes.append(Change(i, j, len(left), len(right), bool(look)))
                sizes = [d[k].rect.br if k is not None else None for d, k in ((da, i), (db, j))]
                (w1, h1), (w2, h2) = (s or sizes[1 - k] for k, s in enumerate(sizes))
                sheet = result.new_page(width=w1 + GAP + w2, height=HEAD + max(h1, h2))
                sheet.draw_rect(sheet.rect, fill=(0.88, 0.88, 0.88), color=None)
                for x, w, doc, k, words, chosen, color, name in (
                        (0, w1, da, i, a, left, RED, names[0]), (w1 + GAP, w2, db, j, b, right, GREEN, names[1])):
                    title = f"{name}, página {k + 1}" if k is not None else f"{name}: no está"
                    writer, font = pymupdf.TextWriter(sheet.rect), engine._font(title)
                    writer.append((x + 6, 13), title, font=font, fontsize=min(9, 9 * (w - 12) / font.text_length(title, 9)))
                    writer.write_text(sheet)
                    if k is None:
                        continue
                    sheet.draw_rect((x, HEAD, x + w, HEAD + doc[k].rect.height), fill=(1, 1, 1), color=None)
                    try:
                        sheet.show_pdf_page(pymupdf.Rect(x, HEAD, x + w, HEAD + doc[k].rect.height), doc, k)
                    except ValueError:  # página sin contenido
                        pass
                    marks = [(r, color) for r in _lines(words[k].words, chosen)] + [(r, BLUE) for r in look]
                    for r, c in marks:
                        sheet.draw_rect(r + (x, HEAD, x, HEAD), fill=c, color=None, fill_opacity=0.28, overlay=True)
            result.subset_fonts()
            with atomic_output(out) as tmp:
                result.save(tmp, garbage=3, deflate=True)
    return changes
