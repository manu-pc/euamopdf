"""Único módulo que usa PyMuPDF. Sus funciones se ejecutan en procesos aparte
(ver workers.py), así que solo reciben y devuelven datos serializables."""
from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
from collections import OrderedDict, defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pymupdf

from . import content as original
from .document import Content, PageRef, Source
from .edits import (TEXT_MARKS, Bookmark, Edit, Field, Link, PageInfo, Protection, from_screen,
                    turn_rect)
from .marks import PageMarks
from .progress import report

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

MAX_PIXELS = 40_000_000


class PdfError(Exception):
    """Error con mensaje apto para mostrar al usuario."""


class PasswordNeeded(PdfError):
    pass


@dataclass(frozen=True)
class Info:
    sizes: list[tuple[float, float]]
    encrypted: bool
    signed: bool


def _open(path: str, password: str = "") -> pymupdf.Document:
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception as e:
        raise PdfError("No es un PDF válido o está demasiado dañado.") from e
    if doc.needs_pass and not doc.authenticate(password):
        raise PasswordNeeded("Contraseña incorrecta." if password else "El PDF pide contraseña.")
    if not doc.is_pdf or not len(doc):
        raise PdfError("El PDF no contiene páginas.")
    return doc


def inspect(path: str, password: str = "") -> Info:
    with _open(path, password) as doc:
        return Info(
            [(p.rect.width, p.rect.height) for p in doc],
            bool(doc.metadata.get("encryption")),
            doc.get_sigflags() > 0,
        )


_cache: OrderedDict[str, pymupdf.Document] = OrderedDict()


def _cached(source: Source) -> pymupdf.Document:
    doc = _cache.get(source.path)
    if doc is None:
        doc = _cache[source.path] = _open(source.path, source.password)
        if len(_cache) > 8:
            _cache.popitem(last=False)[1].close()
    _cache.move_to_end(source.path)
    return doc


def render(source: Source, index: int, rotation: int, scale: float, edits: tuple[Edit, ...] = (),
           values: tuple[tuple[str, str], ...] = ()) -> tuple[int, int, int, bytes]:
    """Devuelve (ancho, alto, bytes por fila, RGB)."""
    edits = tuple(e for e in edits if e.kind != "ocr")  # no se ve
    with edited(source, index, edits, values) as page:
        return _pixels(page, rotation, scale)


@contextmanager
def edited(source: Source, index: int, edits: tuple[Edit, ...], values: tuple = ()) -> Iterator[pymupdf.Page]:
    """Página suelta con los mismos cambios que se harán al guardar."""
    doc = _cached(source)
    if not edits and not values:
        yield doc[index]
        return
    with pymupdf.open() as copy:
        copy.insert_pdf(doc, from_page=index, to_page=index, links=False, annots=True, widgets=True)
        _fill(copy[0], dict(values))
        _apply_edits(copy[0], edits)
        yield copy[0]


def render_blank(size: tuple[float, float], rotation: int, scale: float,
                 edits: tuple[Edit, ...]) -> tuple[int, int, int, bytes]:
    with pymupdf.open() as doc:
        page = doc.new_page(width=size[0], height=size[1])
        _apply_edits(page, edits)
        return _pixels(page, rotation, scale)


def _pixels(page: pymupdf.Page, rotation: int, scale: float) -> tuple[int, int, int, bytes]:
    area = page.rect.width * page.rect.height * scale * scale
    if area > MAX_PIXELS:
        scale *= (MAX_PIXELS / area) ** 0.5
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale).prerotate(rotation), alpha=False)
    return pix.width, pix.height, pix.stride, bytes(pix.samples)


_fonts: dict[str, pymupdf.Font] = {}


def _font(text: str) -> pymupdf.Font:
    """Helvetica incluida en el motor; para otros alfabetos, su fuente universal."""
    for name in ("helv", "cjk"):
        font = _fonts.setdefault(name, pymupdf.Font(name)) if name not in _fonts else _fonts[name]
        if all(font.has_glyph(ord(c)) for c in text):
            break
    return font


def _rgb(color: str) -> tuple[float, ...]:
    return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def _draw_marks(page: pymupdf.Page, marks: PageMarks) -> None:
    """Dibuja en una página sin girar del tamaño con el que se ve la de destino."""
    w, h = page.rect.width, page.rect.height
    for kind, text, *args in marks:
        font = _font(text)
        writer = pymupdf.TextWriter(page.rect)
        if kind == "text":
            slot, size, margin, color = args
            edge, align = slot.split("-")
            width = font.text_length(text, size)
            x = {"left": margin, "center": (w - width) / 2, "right": w - margin - width}[align]
            y = margin + size * 0.75 if edge == "top" else h - margin
            writer.append((x, y), text, font=font, fontsize=size)
            writer.write_text(page, color=_rgb(color))
        else:
            opacity, color, diagonal = args
            room = 0.75 * (w * w + h * h) ** 0.5 if diagonal else 0.85 * w
            size = min(room / max(font.text_length(text, 1), 0.01), min(w, h) / 4)
            center = pymupdf.Point(w / 2, h / 2)
            writer.append((w / 2 - font.text_length(text, size) / 2, h / 2 + size * 0.35), text,
                          font=font, fontsize=size)
            angle = math.degrees(math.atan2(h, w)) if diagonal else 0
            writer.write_text(page, color=_rgb(color), opacity=opacity,
                              morph=(center, pymupdf.Matrix(1, 1).prerotate(angle)))


def render_marks(size: tuple[float, float], marks: PageMarks, scale: float) -> tuple[int, int, int, bytes]:
    """Solo las marcas, sobre fondo transparente (RGBA premultiplicado)."""
    scale = min(scale, (MAX_PIXELS / (size[0] * size[1])) ** 0.5)
    with pymupdf.open() as doc:
        page = doc.new_page(width=size[0], height=size[1])
        _draw_marks(page, marks)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=True)
        return pix.width, pix.height, pix.stride, bytes(pix.samples)


def _place(page: pymupdf.Page, box: pymupdf.Rect, layer: pymupdf.Document, i: int, turn: int) -> None:
    """Estampa la página `i` de `layer`. `page` debe estar sin girar."""
    page.show_pdf_page(box, layer, i, rotate=turn, keep_proportion=False)


def _apply_marks(doc: pymupdf.Document, marks: Sequence[PageMarks]) -> None:
    if not any(marks):
        return
    layer = pymupdf.open()
    where = []
    for pos, items in enumerate(marks):
        if items:
            rect = doc[pos].rect
            _draw_marks(layer.new_page(width=rect.width, height=rect.height), items)
            where.append(pos)
    layer.subset_fonts()
    for i, pos in enumerate(where):
        page = doc[pos]
        page.wrap_contents()  # el contenido original puede dejar la escala cambiada
        turn = page.rotation
        page.set_rotation(0)  # show_pdf_page se descoloca si hay giro y recorte a la vez
        _place(page, page.rect, layer, i, turn)
        page.set_rotation(turn)
    layer.close()


LINE = 1.2  # interlineado de los textos añadidos


def text_size(text: str, size: float) -> tuple[float, float]:
    font, lines = _font(text.replace("\n", "")), text.split("\n")
    return max(max(font.text_length(x, size) for x in lines), size / 2), len(lines) * size * LINE


def _back(turn: int, w: float, h: float) -> pymupdf.Matrix:
    """De la página como se ve a la página sin girar, de tamaño (w, h)."""
    return {0: pymupdf.Matrix(1, 0, 0, 1, 0, 0), 90: pymupdf.Matrix(0, -1, 1, 0, 0, h),
            180: pymupdf.Matrix(-1, 0, 0, -1, w, h), 270: pymupdf.Matrix(0, 1, -1, 0, w, 0)}[turn]


def _apply_edits(page: pymupdf.Page, edits: Sequence[Edit], where: dict | None = None) -> bool:
    """`where` da la posición final de cada página, para los enlaces internos.
    Devuelve True si la censura ha quitado campos de formulario."""
    if not edits:
        return False
    for link in page.get_links():  # antes de quitar el giro: vienen como se ven
        if any(e.kind == "unlink" and _close(link["from"], e.rects[0]) for e in edits):
            page.delete_link(link)
    doc, number = page.parent, page.number
    turn = page.rotation
    size = page.rect.br
    page.set_rotation(0)
    w, h = page.rect.br
    back = _back(turn, w, h)
    assert abs(size.x - (h if turn % 180 else w)) < 0.01

    def place(target: pymupdf.Page, box: pymupdf.Rect, layer: pymupdf.Document, extra: int = 0) -> None:
        _place(target, box, layer, 0, (turn + extra) % 360)

    # Primero lo que cambia el contenido que ya había, luego lo añadido y la censura, que
    # también debe alcanzar a los textos y firmas añadidos. Las anotaciones, al final.
    original.apply_text(page, [e for e in edits if e.kind == "retext"], back, tuple(size), place)
    page = original.apply_images(page, [e for e in edits if e.kind == "reimage"], back, place)
    page.wrap_contents()
    _add_edits(page, [e for e in edits if e.kind in ("ocr", "text", "image")], back, turn, where)
    fields = False
    hidden = [r for e in edits if e.kind == "redact" for r in e.rects]
    if hidden:
        try:
            fields = original.redact(page, hidden, back)
        except original.RedactionError:
            raise PdfError("No se ha podido eliminar todo el texto de una zona censurada. "
                           "No se ha guardado nada.") from None
        page = doc[number]
    _add_edits(page, [e for e in edits if e.kind in (*TEXT_MARKS, "note", "ink", "link", "field")], back, turn, where)
    page.set_rotation(turn)
    return fields


def _close(a, b) -> bool:
    return sum(abs(x - y) for x, y in zip(a, b)) < 4


def _add_edits(page: pymupdf.Page, edits: Sequence[Edit], back: pymupdf.Matrix, turn: int, where: dict | None) -> None:
    for e in edits:
        color = _rgb(e.color)
        boxes = [(pymupdf.Rect(r) * back).normalize() for r in e.rects]
        if e.kind in TEXT_MARKS:
            if turn % 180:  # las líneas se ven horizontales pero en la página van en vertical
                quads = [_quad(r, back) for r in e.rects]
            else:
                quads = [b.quad for b in boxes] if turn == 0 else [_quad(r, back) for r in e.rects]
            annot = getattr(page, f"add_{e.kind}_annot")(quads)
            annot.set_colors(stroke=color)
            annot.update()
        elif e.kind == "note":
            annot = page.add_text_annot(boxes[0].tl, e.text, icon="Note")
            annot.set_colors(stroke=color)
            annot.update()
        elif e.kind == "link":
            for box in boxes:
                if e.page is None:
                    page.insert_link({"kind": pymupdf.LINK_URI, "from": box, "uri": e.text})
                elif where and e.page in where:
                    page.insert_link({"kind": pymupdf.LINK_GOTO, "from": box, "page": where[e.page],
                                      "to": pymupdf.Point(0, 0)})
        elif e.kind == "field":
            _add_field(page, e.field, boxes[0], (turn + e.turn) % 360)
        elif e.kind == "ocr":
            with pymupdf.open(e.path) as layer:
                _place(page, boxes[0], layer, e.page[1], (turn + e.turn) % 360)
        elif e.kind == "ink":
            strokes = [[tuple(pymupdf.Point(p) * back) for p in (s if len(s) > 1 else s * 2)] for s in e.strokes]
            annot = page.add_ink_annot(strokes)
            annot.set_border(width=e.size)
            annot.set_colors(stroke=color)
            annot.update()
        else:
            total = (turn + e.turn) % 360
            bw, bh = boxes[0].width, boxes[0].height
            if total % 180:
                bw, bh = bh, bw
            with pymupdf.open() as layer:
                sheet = layer.new_page(width=bw, height=bh)
                if e.kind == "image":
                    sheet.insert_image(sheet.rect, filename=e.path, keep_proportion=False)
                else:
                    writer = pymupdf.TextWriter(sheet.rect)
                    font = _font(e.text.replace("\n", ""))
                    for n, line in enumerate(e.text.split("\n")):
                        if line:
                            writer.append((0, e.size * (0.95 + LINE * n)), line, font=font, fontsize=e.size)
                    writer.write_text(sheet, color=color)
                    layer.subset_fonts()
                _place(page, boxes[0], layer, 0, total)


def _quad(r, back: pymupdf.Matrix) -> pymupdf.Quad:
    x0, y0, x1, y1 = r
    return pymupdf.Quad(*(pymupdf.Point(p) * back for p in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))))


# --- formularios ---------------------------------------------------------------

_KINDS = {pymupdf.PDF_WIDGET_TYPE_TEXT: "text", pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "check",
          pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio", pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "combo",
          pymupdf.PDF_WIDGET_TYPE_LISTBOX: "list"}


def _on_state(widget: pymupdf.Widget) -> str:
    """Nombre PDF tal como está escrito en el fichero (con sus #xx), sin la barra."""
    states = (widget.button_states() or {}).get("normal") or []
    return next((s for s in states if s != "Off"), "Yes")


def _add_field(page: pymupdf.Page, field: Field, box: pymupdf.Rect, turn: int) -> None:
    w = pymupdf.Widget()
    w.field_type = next(k for k, v in _KINDS.items() if v == field.kind)
    w.field_name = w.field_label = field.name
    w.rect = box
    w.border_width, w.border_color = 0.7, (0.45, 0.45, 0.45)
    w.text_font, w.text_color = "Helv", (0, 0, 0)
    height = box.width if turn % 180 else box.height
    w.text_fontsize = 0 if field.kind == "check" else 11 if field.multiline else max(6, min(12, height * 0.6))
    if field.multiline:
        w.field_flags = pymupdf.PDF_TX_FIELD_IS_MULTILINE
    if field.kind == "combo":
        w.choice_values = [label for _, label in field.choices]
        w.field_flags = pymupdf.PDF_CH_FIELD_IS_COMBO
    w.text_maxlen = field.max_length
    w.field_value = field.value == "Yes" if field.kind == "check" else field.value
    page.add_widget(w)
    if turn:  # que se lea derecho en una página girada
        xref = [x[0] for x in page.annot_xrefs()][-1]
        page.parent.xref_set_key(xref, "MK/R", str(turn))
        next(x for x in page.widgets() if x.xref == xref).update()


def _unique_names(doc: pymupdf.Document, refs: Sequence[PageRef]) -> Sequence[PageRef]:
    """Dos campos con el mismo nombre serían uno solo: se distinguen los de páginas duplicadas."""
    if not any(e.kind == "field" for r in refs for e in r.edits):
        return refs
    used = {w.field_name for page in doc for w in page.widgets()}

    def unique(e: Edit) -> Edit:
        if e.kind != "field":
            return e
        name, n = e.field.name, 2
        while name in used:
            name, n = f"{e.field.name} {n}", n + 1
        used.add(name)
        return replace(e, field=replace(e.field, name=name))
    return [replace(r, edits=tuple(map(unique, r.edits))) for r in refs]


def _layer_words(layer: Edit, size: tuple[float, float], line: int) -> list[tuple]:
    """Palabras reconocidas, en coordenadas de la página de origen."""
    with pymupdf.open(layer.path) as doc:
        page = doc[layer.page[1]]
        w, h = (size[1], size[0]) if layer.turn % 180 else size
        kx, ky = w / page.rect.width, h / page.rect.height
        lines: dict[tuple[int, int], int] = {}
        return [(*turn_rect(from_screen, size, layer.turn, (x0 * kx, y0 * ky, x1 * kx, y1 * ky)), word,
                 lines.setdefault((block, row), line + len(lines)))
                for x0, y0, x1, y1, word, block, row, _ in page.get_text("words")]


def page_info(source: Source, index: int, layer: Edit | None = None) -> PageInfo:
    page = _cached(source)[index]
    m = page.rotation_matrix

    def seen(rect) -> tuple[float, float, float, float]:
        return tuple((pymupdf.Rect(rect) * m).normalize())
    lines: dict[tuple[int, int], int] = {}
    words = tuple((*seen(w[:4]), w[4], lines.setdefault((w[5], w[6]), len(lines))) for w in page.get_text("words"))
    if layer:
        words += tuple(_layer_words(layer, tuple(page.rect.br), len(lines)))
    fields = []
    for w in page.widgets():
        kind = _KINDS.get(w.field_type)
        flags = w.field_flags or 0
        if not kind or not w.field_name or flags & pymupdf.PDF_FIELD_IS_READ_ONLY:
            continue
        button = kind in ("check", "radio")
        value = w.field_value
        if button:
            on = _on_state(w)
            value = on if page.parent.xref_get_key(w.xref, "AS")[1].lstrip("/") not in ("Off", "null") else "Off"
        elif isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        fields.append(Field(
            w.field_name, kind, seen(w.rect), str(value or ""), on if button else "",
            tuple((c, c) if isinstance(c, str) else (c[0], c[1]) for c in w.choice_values or ()),
            multiline=kind == "text" and bool(flags & pymupdf.PDF_TX_FIELD_IS_MULTILINE),
            password=kind == "text" and bool(flags & pymupdf.PDF_TX_FIELD_IS_PASSWORD),
            editable=kind == "combo" and bool(flags & pymupdf.PDF_CH_FIELD_IS_EDIT),
            max_length=w.text_maxlen or 0 if kind == "text" else 0))
    notes = tuple((seen(a.rect), a.info["content"]) for a in page.annots() if a.info.get("content"))
    count = len(page.parent)
    # Al revés que el texto y los campos, los enlaces ya vienen girados.
    links = tuple(Link(tuple(x["from"]), x.get("uri", "") if x["kind"] == pymupdf.LINK_URI else "",
                       x.get("page", -1) if x["kind"] in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED) else -1)
                  for x in page.get_links())
    return PageInfo(words, tuple(fields), notes, original.text_lines(page, m), original.image_boxes(page, m),
                    tuple(x for x in links if x.uri or 0 <= x.page < count))


def substitutes(source: Source, index: int, edit: Edit) -> list[str]:
    """Fuentes parecidas que habrá que usar porque a la del PDF le faltan letras."""
    page = _cached(source)[index]
    plan = original.plan_text(page, edit, page.rotation_matrix)
    if plan is None:
        raise PdfError("No se puede cambiar esta línea.")
    return plan[2]


def save_image(source: Source, index: int, box: tuple, target: str) -> None:
    """Guarda en PNG la imagen original que ocupa `box`, con su transparencia."""
    page = _cached(source)[index]
    for info in page.get_image_info(xrefs=True):
        if info["xref"] and _close((pymupdf.Rect(info["bbox"]) * page.rotation_matrix).normalize(), box):
            doc = page.parent
            pix = pymupdf.Pixmap(doc, info["xref"])
            if pix.colorspace is None or pix.colorspace.n > 3:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            kind, mask = doc.xref_get_key(info["xref"], "SMask")
            if kind == "xref":
                alpha = pymupdf.Pixmap(doc, int(mask.split()[0]))
                if (alpha.width, alpha.height) == (pix.width, pix.height):
                    pix = pymupdf.Pixmap(pymupdf.Pixmap(pix, 0) if pix.alpha else pix, alpha)
            with atomic_output(target) as tmp:
                pix.save(tmp, "png")
            return
    raise PdfError("No se encuentra la imagen.")


def _fill(page: pymupdf.Page, values: dict[str, str]) -> None:
    if not values:
        return
    doc = page.parent
    for w in page.widgets():
        value = values.get(w.field_name)
        if value is None:
            continue
        if _KINDS.get(w.field_type) in ("check", "radio"):
            # A mano: Widget.update no distingue bien las opciones de un grupo.
            state = "/" + (value if value == _on_state(w) else "Off")
            doc.xref_set_key(w.xref, "AS", state)
            holder, (kind, parent) = w.xref, doc.xref_get_key(w.xref, "Parent")
            if doc.xref_get_key(w.xref, "T")[0] == "null" and kind == "xref":
                holder = int(parent.split()[0])
            doc.xref_set_key(holder, "V", "/" + value)
        else:
            labels = {c[0]: c[1] for c in w.choice_values or () if not isinstance(c, str)}
            if _KINDS.get(w.field_type) == "combo" and value in labels:
                # Se ve el texto de la opción, pero el valor guardado es su código.
                w.field_value = labels[value]
                w.update()
                holder, (kind, parent) = w.xref, doc.xref_get_key(w.xref, "Parent")
                if doc.xref_get_key(w.xref, "T")[0] == "null" and kind == "xref":
                    holder = int(parent.split()[0])
                doc.xref_set_key(holder, "V", pymupdf.get_pdf_str(value))
            else:
                w.field_value = value
                w.update()


def outline(refs: Sequence[PageRef], sources: dict[int, Source]) -> list[Bookmark]:
    """Marcadores de los PDF de origen que apuntan a páginas del documento."""
    first = _positions(refs)
    used = list(dict.fromkeys(r.source for r in refs if r.source is not None))
    result: list[Bookmark] = []
    for sid in used:
        with _open(sources[sid].path, sources[sid].password) as doc:
            entries = doc.get_toc(simple=False)
        base = 0
        if len(used) > 1:
            start = min((p, key) for key, p in first.items() if key[0] == sid)[1]
            result.append(Bookmark(1, Path(sources[sid].name).stem, start))
            base = 1
        for level, title, page, dest in entries:
            if (sid, page - 1) in first:
                to = dest.get("to")
                result.append(Bookmark(base + level, title, (sid, page - 1), to.y if to is not None else None))
    return _levelled(result)


def _positions(refs: Sequence[PageRef]) -> dict[tuple[int | None, int], int]:
    first: dict[tuple[int | None, int], int] = {}
    for pos, r in enumerate(refs):
        first.setdefault((r.source, r.index), pos)
    return first


def _levelled(items: list[Bookmark]) -> list[Bookmark]:
    """Cierra los huecos de nivel que dejan los marcadores eliminados."""
    out, parents = [], []
    for b in items:
        while parents and parents[-1] >= b.level:
            parents.pop()
        parents.append(b.level)
        out.append(replace(b, level=len(parents)))
    return out


def _toc(content: Content) -> list[list]:
    first = _positions(content.pages)
    marks = outline(content.pages, content.sources) if content.bookmarks is None else \
        _levelled([b for b in content.bookmarks if b.page in first])
    return [[b.level, b.title, first[b.page] + 1,
             {"kind": pymupdf.LINK_GOTO, "to": pymupdf.Point(0, b.top or 0), "zoom": 0}] for b in marks]


def chapters(content: Content) -> list[tuple[str, list[int]]]:
    """Divide por marcadores de primer nivel. Lo anterior al primero va en su propio grupo."""
    starts: dict[int, str] = {}
    for item in _toc(content):
        if item[0] == 1:
            starts.setdefault(item[2] - 1, item[1])
    if not starts:
        return []
    starts.setdefault(0, "Inicio")
    cuts = sorted(starts)
    return [(starts[a], list(range(a, b))) for a, b in zip(cuts, cuts[1:] + [len(content.pages)])]


def _is_untouched(content: Content) -> bool:
    refs, sources = content.pages, content.sources
    if any(content.marks) or content.values or content.protection or content.clean \
            or content.bookmarks is not None:
        return False
    ids = {r.source for r in refs}
    if len(ids) != 1 or None in ids:
        return False
    src = sources[refs[0].source]
    if src.password or any(r.rotation or r.edits or r.index != i for i, r in enumerate(refs)):
        return False
    with _open(src.path) as doc:
        return len(doc) == len(refs) and not doc.metadata.get("encryption")


_KEEP = ("OCProperties", "Metadata", "Lang", "ViewerPreferences", "PageLayout", "OutputIntents", "MarkInfo")


def _select(doc: pymupdf.Document, order: list[int]) -> None:
    """Document.select, pero sin perder formularios, capas, adjuntos ni metadatos XMP."""
    root = doc.pdf_catalog()
    keep = {k: doc.xref_get_key(root, k) for k in _KEEP}
    keep["Names/EmbeddedFiles"] = doc.xref_get_key(root, "Names/EmbeddedFiles")
    kind, value = doc.xref_get_key(root, "AcroForm")
    form = int(value.split()[0]) if kind == "xref" else root
    prefix = "" if kind == "xref" else "AcroForm/"
    acro = {k: doc.xref_get_key(form, prefix + k) for k in ("DR", "DA", "Q", "NeedAppearances", "SigFlags")}

    doc.select(order)

    root = doc.pdf_catalog()
    for key, (kind, value) in keep.items():
        if kind != "null" and doc.xref_get_key(root, key)[0] == "null":
            doc.xref_set_key(root, key, pymupdf.get_pdf_str(value) if kind == "string" else value)
    # select descarta el formulario; los campos siguen en las páginas y basta con
    # volver a enlazar los que quedan (así no reaparecen los de páginas eliminadas).
    form = doc.get_new_xref()
    doc.update_object(form, "<<>>")
    for key, (kind, value) in acro.items():
        if kind != "null":
            doc.xref_set_key(form, key, pymupdf.get_pdf_str(value) if kind == "string" else value)
    doc.xref_set_key(root, "AcroForm", f"{form} 0 R")
    _link_fields(doc)


def _link_fields(doc: pymupdf.Document) -> None:
    """Pone en el formulario los campos que hay en las páginas, y ninguno más."""
    root = doc.pdf_catalog()
    fields: dict[int, None] = {}
    for page in doc:
        for xref, kind, _ in page.annot_xrefs():
            if kind != pymupdf.PDF_ANNOT_WIDGET:
                continue
            for _ in range(50):
                k, parent = doc.xref_get_key(xref, "Parent")
                if k != "xref":
                    break
                xref = int(parent.split()[0])
            fields[xref] = None
    if fields:
        form = int(doc.xref_get_key(root, "AcroForm")[1].split()[0])  # _select lo deja siempre indirecto
        doc.xref_set_key(form, "Fields", "[" + " ".join(f"{x} 0 R" for x in fields) + "]")
    else:
        doc.xref_set_key(root, "AcroForm", "null")


def _clean(doc: pymupdf.Document) -> None:
    """Título, autor, programas, fechas, XMP y datos privados de otros programas."""
    doc.set_metadata({})
    doc.del_xml_metadata()
    for xref in [doc.pdf_catalog(), *(p.xref for p in doc)]:
        for key in ("PieceInfo", "Metadata", "LastModified", "Thumb"):
            if doc.xref_get_key(xref, key)[0] != "null":
                doc.xref_set_key(xref, key, "null")


def _compose(content: Content, out: str) -> None:
    refs, sources = content.pages, content.sources
    # Cada grupo es (origen, nº de aparición): así una página duplicada es una copia
    # independiente, y los enlaces internos entre páginas del mismo origen se conservan.
    groups: dict[tuple[int, int], dict[int, int]] = {}
    seen: dict[tuple[int, int], int] = defaultdict(int)
    for pos, r in enumerate(refs):
        if r.source is None:
            continue
        n = seen[r.source, r.index]
        seen[r.source, r.index] += 1
        groups.setdefault((r.source, n), {})[r.index] = pos

    physical = [-1] * len(refs)
    doc = None
    for (sid, _), wanted in groups.items():
        part = _open(sources[sid].path, sources[sid].password)
        values = {name: v for (s, name), v in content.values if s == sid}
        if values:  # antes de mezclar, que puede cambiar el nombre a campos repetidos
            for index in wanted:
                _fill(part[index], values)
        if doc is None:
            doc = part  # el primero hace de base: conserva metadatos y formularios
            for index, pos in wanted.items():
                physical[pos] = index
            continue
        # Se inserta entero y luego se seleccionan las páginas: recortarlo antes
        # perdería sus formularios.
        offset = len(doc)
        doc.insert_pdf(part, links=True, annots=True, widgets=True)
        part.close()
        for index, pos in wanted.items():
            physical[pos] = offset + index
    if doc is None:
        doc = pymupdf.open()
    for pos, r in enumerate(refs):
        if r.source is None:
            doc.new_page(width=r.size[0], height=r.size[1])
            physical[pos] = len(doc) - 1

    _select(doc, physical)
    where, fields_gone = _positions(refs), False
    refs = _unique_names(doc, refs)
    for pos, r in enumerate(refs):
        if r.edits:
            fields_gone |= _apply_edits(doc[pos], r.edits, where)
        if r.rotation:
            page = doc[pos]
            page.set_rotation((page.rotation + r.rotation) % 360)
    _apply_marks(doc, content.marks)
    if fields_gone:
        _link_fields(doc)
    if any(e.kind == "redact" for r in refs for e in r.edits):
        # La estructura de accesibilidad puede repetir el texto censurado.
        for key in ("StructTreeRoot", "MarkInfo"):
            doc.xref_set_key(doc.pdf_catalog(), key, "null")
    doc.set_toc(_toc(content))
    if content.clean:
        _clean(doc)
    # garbage=3 retira de verdad el contenido de las páginas eliminadas.
    doc.save(out, garbage=3, deflate=True, **encryption(content.protection))
    doc.close()


def encryption(p: Protection | None) -> dict:
    """Argumentos de Document.save."""
    if p is None:
        return {"encryption": pymupdf.PDF_ENCRYPT_NONE}
    allowed = pymupdf.PDF_PERM_ACCESSIBILITY
    if p.can_print:
        allowed |= pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_PRINT_HQ
    if p.can_copy:
        allowed |= pymupdf.PDF_PERM_COPY
    if p.can_modify:
        allowed |= (pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE | pymupdf.PDF_PERM_FORM
                    | pymupdf.PDF_PERM_ASSEMBLE)
    return {"encryption": pymupdf.PDF_ENCRYPT_AES_256, "user_pw": p.user, "owner_pw": p.owner or p.user,
            "permissions": allowed}


def check_output(path: str, pages: int, protection: Protection | None = None) -> None:
    password = (protection.owner or protection.user) if protection else ""
    with _open(path, password) as doc:
        if len(doc) != pages:
            raise PdfError("La comprobación del PDF generado ha fallado; no se ha guardado nada.")


def tmp_prefix(pid: int) -> str:
    """Temporales reconocibles: si se cancela la tarea, la ventana borra los de ese proceso."""
    return f".euamopdf-{pid}-"


def _new_mode() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


@contextmanager
def _writing() -> Iterator[None]:
    try:
        yield
    except OSError as e:
        raise PdfError(f"No se ha podido guardar: {e.strerror or e}.") from e


@contextmanager
def atomic_output(target: str) -> Iterator[str]:
    """Da una ruta temporal; si todo va bien, sustituye `target` de una vez."""
    target = os.path.realpath(target)
    with _writing():
        fd, tmp = tempfile.mkstemp(prefix=tmp_prefix(os.getpid()), dir=os.path.dirname(target))
        os.close(fd)
        try:
            yield tmp
            os.chmod(tmp, os.stat(target).st_mode & 0o777 if os.path.exists(target) else _new_mode())
            with open(tmp, "rb") as f:
                os.fsync(f.fileno())
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


class OutputFolder:
    """Varios ficheros: se preparan aparte y aparecen al terminar, sin pisar ninguno."""

    def __init__(self, folder: str):
        self.folder = folder
        self._items: list[tuple[str, str, str]] = []

    def __enter__(self) -> OutputFolder:
        with _writing():
            self.tmp = tempfile.mkdtemp(prefix=tmp_prefix(os.getpid()), dir=self.folder)
        return self

    def __exit__(self, *exc) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new(self, name: str, ext: str) -> str:
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .")[:100] or "parte"
        path = os.path.join(self.tmp, f"{len(self._items)}{ext}")
        self._items.append((path, name, ext))
        return path

    def publish(self) -> list[str]:
        written = []
        with _writing():
            for tmp, name, ext in self._items:
                path, n = os.path.join(self.folder, name + ext), 2
                while os.path.exists(path):
                    path, n = os.path.join(self.folder, f"{name} ({n}){ext}"), n + 1
                os.chmod(tmp, _new_mode())
                os.rename(tmp, path)
                written.append(path)
        return written


def compose(content: Content, out: str) -> None:
    """Genera el PDF en `out` y comprueba que se puede abrir."""
    if not content.pages:
        raise PdfError("El documento no tiene páginas.")
    if _is_untouched(content):
        shutil.copyfile(content.sources[content.pages[0].source].path, out)  # idéntico, firmas incluidas
    else:
        _compose(content, out)
    check_output(out, len(content.pages), content.protection)


def build(content: Content, target: str) -> None:
    with atomic_output(target) as tmp:
        compose(content, tmp)


def split(content: Content, folder: str, parts: list[tuple[str, list[int]]]) -> list[str]:
    """Un fichero por parte. Nunca pisa ficheros existentes."""
    with OutputFolder(folder) as out:
        for i, (name, rows) in enumerate(parts):
            report(i, len(parts))
            compose(content.subset(rows), out.new(name, ".pdf"))
        return out.publish()
