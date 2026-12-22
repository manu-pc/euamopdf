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
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from .document import Content, PageRef, Source
from .edits import TEXT_MARKS, Edit, Field, PageInfo, Protection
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
    doc = _cached(source)
    if not edits and not values:
        return _pixels(doc[index], rotation, scale)
    with pymupdf.open() as copy:  # página suelta con los mismos cambios que se harán al guardar
        copy.insert_pdf(doc, from_page=index, to_page=index, links=False, annots=True, widgets=True)
        _fill(copy[0], dict(values))
        _apply_edits(copy[0], edits)
        return _pixels(copy[0], rotation, scale)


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


def _apply_edits(page: pymupdf.Page, edits: Sequence[Edit]) -> None:
    if not edits:
        return
    turn = page.rotation
    size = page.rect.br
    page.set_rotation(0)
    w, h = page.rect.br
    # De la página como se ve a la página sin girar.
    back = {0: pymupdf.Matrix(1, 0, 0, 1, 0, 0), 90: pymupdf.Matrix(0, -1, 1, 0, 0, h),
            180: pymupdf.Matrix(-1, 0, 0, -1, w, h), 270: pymupdf.Matrix(0, 1, -1, 0, w, 0)}[turn]
    assert abs(size.x - (h if turn % 180 else w)) < 0.01
    page.wrap_contents()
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
    page.set_rotation(turn)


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


def page_info(source: Source, index: int) -> PageInfo:
    page = _cached(source)[index]
    m = page.rotation_matrix

    def seen(rect) -> tuple[float, float, float, float]:
        return tuple((pymupdf.Rect(rect) * m).normalize())
    lines: dict[tuple[int, int], int] = {}
    words = tuple((*seen(w[:4]), w[4], lines.setdefault((w[5], w[6]), len(lines))) for w in page.get_text("words"))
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
    return PageInfo(words, tuple(fields), notes)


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


def _toc(refs: list[PageRef], sources: dict[int, Source]) -> list[list]:
    """Marcadores de los orígenes, con las páginas en su nueva posición."""
    first: dict[tuple[int, int], int] = {}
    used: list[int] = []
    for pos, r in enumerate(refs):
        if r.source is None:
            continue
        first.setdefault((r.source, r.index), pos)
        if r.source not in used:
            used.append(r.source)
    result: list[list] = []
    for sid in used:
        with _open(sources[sid].path, sources[sid].password) as doc:
            entries = doc.get_toc(simple=False)
        base = 0
        if len(used) > 1:
            start = min(p for (s, _), p in first.items() if s == sid)
            result.append([1, Path(sources[sid].name).stem, start + 1])
            base = 1
        parents: list[int] = []  # niveles originales de los antecesores conservados
        for level, title, page, dest in entries:
            pos = first.get((sid, page - 1))
            if pos is None:
                continue
            while parents and parents[-1] >= level:
                parents.pop()
            parents.append(level)
            item = [base + len(parents), title, pos + 1]
            if dest.get("to") is not None:
                item.append({"kind": pymupdf.LINK_GOTO, "to": dest["to"], "zoom": dest.get("zoom", 0)})
            result.append(item)
    return result


def chapters(refs: list[PageRef], sources: dict[int, Source]) -> list[tuple[str, list[int]]]:
    """Divide por marcadores de primer nivel. Lo anterior al primero va en su propio grupo."""
    starts: dict[int, str] = {}
    for item in _toc(refs, sources):
        if item[0] == 1:
            starts.setdefault(item[2] - 1, item[1])
    if not starts:
        return []
    starts.setdefault(0, "Inicio")
    cuts = sorted(starts)
    return [(starts[a], list(range(a, b))) for a, b in zip(cuts, cuts[1:] + [len(refs)])]


def _is_untouched(content: Content) -> bool:
    refs, sources = content.pages, content.sources
    if any(content.marks) or content.values or content.protection:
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
        form = doc.get_new_xref()
        doc.update_object(form, "<<>>")
        for key, (kind, value) in acro.items():
            if kind != "null":
                doc.xref_set_key(form, key, pymupdf.get_pdf_str(value) if kind == "string" else value)
        doc.xref_set_key(form, "Fields", "[" + " ".join(f"{x} 0 R" for x in fields) + "]")
        doc.xref_set_key(root, "AcroForm", f"{form} 0 R")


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
    for pos, r in enumerate(refs):
        if r.edits:
            _apply_edits(doc[pos], r.edits)
        if r.rotation:
            page = doc[pos]
            page.set_rotation((page.rotation + r.rotation) % 360)
    _apply_marks(doc, content.marks)
    doc.set_toc(_toc(refs, sources))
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
