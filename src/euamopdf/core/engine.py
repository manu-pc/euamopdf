"""Único módulo que usa PyMuPDF. Sus funciones se ejecutan en procesos aparte
(ver workers.py), así que solo reciben y devuelven datos serializables."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from .document import PageRef, Source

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


def render(source: Source, index: int, rotation: int, scale: float) -> tuple[int, int, int, bytes]:
    """Devuelve (ancho, alto, bytes por fila, RGB)."""
    doc = _cache.get(source.path)
    if doc is None:
        doc = _cache[source.path] = _open(source.path, source.password)
        if len(_cache) > 8:
            _cache.popitem(last=False)[1].close()
    _cache.move_to_end(source.path)
    page = doc[index]
    area = page.rect.width * page.rect.height * scale * scale
    if area > MAX_PIXELS:
        scale *= (MAX_PIXELS / area) ** 0.5
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale).prerotate(rotation), alpha=False)
    return pix.width, pix.height, pix.stride, bytes(pix.samples)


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


def _is_untouched(refs: list[PageRef], sources: dict[int, Source]) -> bool:
    ids = {r.source for r in refs}
    if len(ids) != 1 or None in ids:
        return False
    src = sources[refs[0].source]
    if src.password or any(r.rotation or r.index != i for i, r in enumerate(refs)):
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


def _compose(refs: list[PageRef], sources: dict[int, Source], out: str) -> None:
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
        if r.rotation:
            page = doc[pos]
            page.set_rotation((page.rotation + r.rotation) % 360)
    doc.set_toc(_toc(refs, sources))
    # garbage=3 retira de verdad el contenido de las páginas eliminadas.
    doc.save(out, garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
    doc.close()


def build(refs: list[PageRef], sources: dict[int, Source], target: str) -> None:
    """Escribe el PDF en un temporal, lo comprueba y sustituye `target` de una vez."""
    if not refs:
        raise PdfError("El documento no tiene páginas.")
    target = os.path.realpath(target)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".euamopdf-", suffix=".tmp", dir=os.path.dirname(target))
        os.close(fd)
    except OSError as e:
        raise PdfError(f"No se puede escribir en la carpeta: {e.strerror}.") from e
    try:
        if _is_untouched(refs, sources):
            shutil.copyfile(sources[refs[0].source].path, tmp)  # idéntico, firmas incluidas
        else:
            _compose(refs, sources, tmp)
        with _open(tmp) as check:
            if len(check) != len(refs):
                raise PdfError("La comprobación del PDF generado ha fallado; no se ha guardado nada.")
        if os.path.exists(target):
            mode = os.stat(target).st_mode & 0o777
        else:
            mask = os.umask(0)
            os.umask(mask)
            mode = 0o666 & ~mask
        os.chmod(tmp, mode)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except OSError as e:
        raise PdfError(f"No se ha podido guardar: {e.strerror or e}.") from e
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def split(refs: list[PageRef], sources: dict[int, Source], folder: str,
          parts: list[tuple[str, list[int]]]) -> list[str]:
    """Un fichero por parte. Nunca pisa ficheros existentes."""
    written = []
    for name, rows in parts:
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .")[:100] or "parte"
        path, n = os.path.join(folder, f"{name}.pdf"), 2
        while os.path.exists(path):
            path, n = os.path.join(folder, f"{name} ({n}).pdf"), n + 1
        build([refs[r] for r in rows], sources, path)
        written.append(path)
    return written
