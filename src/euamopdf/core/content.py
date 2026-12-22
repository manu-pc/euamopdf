"""Cambios sobre el contenido que ya tenía la página: texto, imágenes y censura.

Todas las funciones esperan la página sin girar y `back`, la matriz que lleva de las
coordenadas de la página vista a las de la página sin girar.
"""
from __future__ import annotations

import difflib
import io
import re
import subprocess
import unicodedata
from dataclasses import dataclass

import pymupdf

from .edits import Edit, Rect, TextLine

# --- líneas de texto -------------------------------------------------------------


@dataclass
class _Char:
    c: str
    x: float  # origen, en la página vista
    y: float
    end: float
    font: str
    size: float
    color: int
    flags: int


def _lines(page: pymupdf.Page, seen: pymupdf.Matrix) -> list[tuple[Rect, list[_Char]]]:
    """Líneas que se ven horizontales. `seen` lleva a coordenadas de la página vista."""
    result = []
    turn = pymupdf.Matrix(seen.a, seen.b, seen.c, seen.d, 0, 0)
    for block in page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        for line in block.get("lines", ()):
            way = pymupdf.Point(line["dir"]) * turn
            if way.x < 0.999:
                continue
            chars, area = [], pymupdf.EMPTY_RECT()
            for s in line["spans"]:
                if not s.get("alpha", 255):  # capa invisible de un reconocimiento de texto
                    continue
                for ch in s["chars"]:
                    o = pymupdf.Point(ch["origin"]) * seen
                    box = (pymupdf.Rect(ch["bbox"]) * seen).normalize()
                    chars.append(_Char(ch["c"], o.x, o.y, box.x1, s["font"], s["size"], s["color"], s["flags"]))
                    if not ch["c"].isspace():
                        # Algunas fuentes (Cambria Math) declaran una altura de varias líneas.
                        area |= pymupdf.Rect(box.x0, max(box.y0, o.y - 1.3 * s["size"]),
                                             box.x1, min(box.y1, o.y + 0.5 * s["size"]))
            while chars and chars[-1].c.isspace():
                chars.pop()
            if not any(not c.c.isspace() for c in chars):
                continue
            result.append((tuple(area), chars))
    return result


def text_lines(page: pymupdf.Page, seen: pymupdf.Matrix) -> tuple[TextLine, ...]:
    return tuple(TextLine(rect, "".join(c.c for c in chars), max(c.size for c in chars),
                          f"#{chars[0].color:06x}") for rect, chars in _lines(page, seen))


def _drawn(c: str) -> bool:
    """Ni espacios ni caracteres invisibles (marcas de orden, espacios de ancho cero...)."""
    return not c.isspace() and unicodedata.category(c) not in ("Cf", "Cc")


def _family(font: str) -> str:
    """ABCDEF+Arial-BoldMT -> Arial"""
    name = re.sub(r"(PS)?(MT)?$", "", re.split(r"[-,]", _base_name(font))[0])
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)


def _base_name(font: str) -> str:
    return font.split("+")[-1]


def _embedded(page: pymupdf.Page, name: str) -> tuple[pymupdf.Font, set[str]] | None:
    """Fuente incrustada y letras que sabe escribir. Muchas vienen sin tabla Unicode:
    se reconstruye a partir de las letras que ya aparecen en la página."""
    from fontTools.ttLib import TTFont, newTable
    from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

    # Puede haber varios subconjuntos con el mismo nombre; se usa el primero que sirva.
    xref = next((f[0] for f in page.get_fonts(full=True) if _base_name(f[3]) == _base_name(name)), 0)
    if not xref:
        return None
    try:
        _, ext, _, data = page.parent.extract_font(xref)
        glyphs = {c[0]: c[1] for t in page.get_texttrace() if _base_name(t["font"]) == _base_name(name)
                  for c in t["chars"] if c[1] > 0 and c[0] != 0xFFFD}
        if not data or not glyphs:
            return None
        if ext not in ("ttf", "otf"):  # Type 1 o CFF: suelen llevar los nombres de sus letras
            font = pymupdf.Font(fontbuffer=data)
            known = {chr(u) for u, g in glyphs.items() if font.has_glyph(u) == g}
            if len(known) > len(glyphs) / 2 or ext not in ("cff", "cid"):
                return (font, known) if known else None
            data = _wrap_cff(data)
        tt = TTFont(io.BytesIO(data))
        order = tt.getGlyphOrder()
        table = CmapSubtable.newSubtable(12)
        table.platformID, table.platEncID, table.language, table.format = 3, 10, 0, 12
        table.reserved, table.length, table.nGroups = 0, 0, 0
        table.cmap = {u: order[g] for u, g in glyphs.items() if g < len(order)}
        if not table.cmap:
            return None
        tt["cmap"] = newTable("cmap")
        tt["cmap"].tableVersion, tt["cmap"].tables = 0, [table]
        out = io.BytesIO()
        tt.save(out)
        return pymupdf.Font(fontbuffer=out.getvalue()), {chr(u) for u in table.cmap}
    except Exception:  # fuente rara o dañada: se usará una parecida
        return None


def _wrap_cff(data: bytes) -> bytes:
    """Contenido CFF suelto -> fuente OpenType, a la que se le puede poner tabla Unicode."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.basePen import NullPen
    from fontTools.ttLib import TTFont, newTable

    tt = TTFont(sfntVersion="OTTO")
    table = newTable("CFF ")
    table.decompile(data, tt)
    top = table.cff.topDictIndex[0]
    order = list(top.charset)
    tt.setGlyphOrder(order)
    widths = {}
    for name in order:
        glyph = top.CharStrings[name]
        glyph.draw(NullPen())
        widths[name] = (round(glyph.width), 0)
    fb = FontBuilder(unitsPerEm=round(1 / (top.FontMatrix[0] if hasattr(top, "FontMatrix") else 0.001)), font=tt)
    fb.setupHead(unitsPerEm=fb.font["head"].unitsPerEm if "head" in fb.font else 1000)
    tt["CFF "] = table
    fb.setupHorizontalMetrics(widths)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupCharacterMap({})
    fb.setupMaxp()
    fb.setupPost()
    out = io.BytesIO()
    tt.save(out)
    return out.getvalue()


def _system_font(name: str, flags: int, text: str) -> tuple[pymupdf.Font, str]:
    """La fuente instalada más parecida; en último caso, una de las incluidas."""
    base = _base_name(name)
    bold = bool(flags & 16) or "bold" in base.lower()
    italic = bool(flags & 2) or "italic" in base.lower() or "oblique" in base.lower()
    family = _family(name)
    query = f"{family}:bold={'true' if bold else 'false'}:slant={100 if italic else 0}:weight={200 if bold else 80}"
    try:
        path, found = subprocess.run(["fc-match", "-f", "%{file}|%{family}", re.sub(r"[^\w :=]", "", query)],
                                     capture_output=True, text=True, timeout=10).stdout.split("|")
        font = pymupdf.Font(fontfile=path)
        generic = found.split(",")[0]
        # fontconfig siempre responde algo; si es su comodín, mejor respetar el tipo de letra.
        fallback = subprocess.run(["fc-match", "-f", "%{family}", "familia inexistente"], capture_output=True,
                                  text=True, timeout=10).stdout.split(",")[0]
        same = generic.replace(" ", "").lower() == family.replace(" ", "").lower()
        if (same or generic != fallback) and all(font.has_glyph(ord(c)) for c in text):
            return font, generic
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        pass
    kind = "co" if flags & 8 else "ti" if flags & 4 else "he"
    code = {"he": ("helv", "hebo", "heit", "hebi"), "ti": ("tiro", "tibo", "tiit", "tibi"),
            "co": ("cour", "cobo", "coit", "cobi")}[kind][bold + 2 * italic]
    label = {"he": "Helvetica", "ti": "Times", "co": "Courier"}[kind]
    font = pymupdf.Font(code)
    if not all(font.has_glyph(ord(c)) for c in text):
        font, label = pymupdf.Font("cjk"), "Droid Sans Fallback"
    return font, label


def _find(page: pymupdf.Page, edit: Edit, seen: pymupdf.Matrix) -> list[_Char] | None:
    x, y = edit.rects[0][:2]
    same = [(abs(r[0] - x) + abs(r[1] - y), i, chars) for i, (r, chars) in enumerate(_lines(page, seen))
            if "".join(c.c for c in chars) == edit.old]
    best = min(same, default=None)
    return best[2] if best and best[0] < 3 else None


def plan_text(page: pymupdf.Page, edit: Edit, seen: pymupdf.Matrix):
    """Qué hay que reescribir: (caracteres viejos que se borran, tramos nuevos, fuentes sustituidas).

    Lo anterior al primer cambio no se toca, y lo que se conserva detrás mantiene su
    fuente y su separación: solo se desplaza."""
    old = _find(page, edit, seen)
    if old is None:
        return None
    new = edit.text
    first = next((i for i, (a, b) in enumerate(zip(edit.old, new)) if a != b), min(len(edit.old), len(new)))
    if first == len(edit.old) == len(new):
        return [], [], []
    tail_old, tail_new = old[first:], new[first:]
    styled: list[tuple[str, _Char, int | None]] = []  # letra, estilo y, si se conserva, su posición
    match = difflib.SequenceMatcher(None, edit.old[first:], tail_new, autojunk=False)
    for tag, i1, i2, j1, j2 in match.get_opcodes():
        if tag == "equal":
            styled += [(tail_old[i].c, tail_old[i], i) for i in range(i1, i2)]
        elif tag != "delete":  # lo insertado toma el estilo de lo que sustituye o de lo que tiene delante
            at = first + i1
            before = tag == "insert" and at and (at == len(old) or not old[at - 1].c.isspace())
            like = old[at - 1] if before else old[at]
            styled += [(c, like, None) for c in tail_new[j1:j2]]
    fonts: dict[str, tuple] = {}
    replaced: list[str] = []

    def font_for(style: _Char, c: str) -> pymupdf.Font:
        if style.font not in fonts:
            fonts[style.font] = _embedded(page, style.font)
        own = fonts[style.font]
        if own and (c in own[1]):
            return own[0]
        key = "+" + style.font
        if key not in fonts:
            text = "".join({ch for ch, s, _ in styled if s.font == style.font and _drawn(ch) and not (own and ch in own[1])})
            fonts[key] = _system_font(style.font, style.flags, text)
        name = fonts[key][1]
        if name.replace(" ", "").lower() != _family(style.font).replace(" ", "").lower() and name not in replaced:
            replaced.append(name)
        return fonts[key][0]

    pen = old[first].x if first < len(old) else old[-1].end
    runs: list[tuple[pymupdf.Font, float, int, float, float, str]] = []
    previous = None  # posición del último conservado: entre vecinos se respeta la separación
    for c, style, index in styled:
        kept = index is not None
        if kept and index and previous == index - 1 and style.x > tail_old[previous].x:
            pen = last_x + style.x - tail_old[previous].x
        last_x = pen
        if _drawn(c):
            runs.append((font_for(style, c), style.size, style.color, pen, style.y, c))
            pen += runs[-1][0].text_length(c, style.size)
        elif c.isspace():
            pen += (style.end - style.x) if kept else style.size * 0.27
        if kept:
            pen = last_x + style.end - style.x
        previous = index
    return tail_old, runs, replaced


def apply_text(page: pymupdf.Page, edits: list[Edit], back: pymupdf.Matrix, size: tuple[float, float], place) -> None:
    seen = ~back
    plans = [p for p in (plan_text(page, e, seen) for e in edits) if p]
    marked = False
    for old, _, _ in plans:
        if old:
            # Una franja fina a media altura solo toca los caracteres de esta línea.
            mid = old[0].y - 0.25 * old[0].size
            strip = pymupdf.Rect(old[0].x + 0.2, mid - 0.5, max(c.end for c in old) - 0.2, mid + 0.5)
            page.add_redact_annot((strip * back).normalize(), fill=False, cross_out=False)
            marked = True
    if marked:
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    if not any(runs for _, runs, _ in plans):
        return
    with pymupdf.open() as layer:
        sheet = layer.new_page(width=size[0], height=size[1])
        for _, runs, _ in plans:
            i = 0
            while i < len(runs):  # un escritor por color; dentro, cada letra en su sitio
                writer, color = pymupdf.TextWriter(sheet.rect), runs[i][2]
                while i < len(runs) and runs[i][2] == color:
                    font, fs, _, x, y, c = runs[i]
                    writer.append((x, y), c, font=font, fontsize=fs)
                    i += 1
                writer.write_text(sheet, color=pymupdf.sRGB_to_pdf(color))
        layer.subset_fonts()
        place(page, page.rect, layer)


# --- imágenes ---------------------------------------------------------------------


def _direct_images(page: pymupdf.Page) -> dict[int, list[str]]:
    """Imágenes dibujadas directamente por la página: xref -> nombres con que se usan."""
    names: dict[int, list[str]] = {}
    for item in page.get_images(full=True):
        if item[9] == 0:
            names.setdefault(item[0], []).append(item[7])
    return names


def image_boxes(page: pymupdf.Page, seen: pymupdf.Matrix) -> tuple[Rect, ...]:
    direct = _direct_images(page)
    return tuple(tuple((pymupdf.Rect(i["bbox"]) * seen).normalize()) for i in page.get_image_info(xrefs=True)
                 if i["xref"] in direct)


def _own_resources(page: pymupdf.Page) -> int:
    """Copia de los recursos solo para esta página, que podían ser compartidos.
    Devuelve el xref de su diccionario XObject."""
    doc, node = page.parent, page.xref
    kind, value = doc.xref_get_key(node, "Resources")
    while kind == "null":  # heredados
        up, parent = doc.xref_get_key(node, "Parent")
        if up != "xref":
            kind, value = "dict", "<<>>"
            break
        node = int(parent.split()[0])
        kind, value = doc.xref_get_key(node, "Resources")

    def copy(kind: str, value: str) -> int:
        new = doc.get_new_xref()
        doc.update_object(new, doc.xref_object(int(value.split()[0])) if kind == "xref" else value)
        return new
    resources = copy(kind, value)
    kind, value = doc.xref_get_key(resources, "XObject")
    objects = copy(kind, value) if kind in ("xref", "dict") else copy("dict", "<<>>")
    doc.xref_set_key(resources, "XObject", f"{objects} 0 R")
    doc.xref_set_key(page.xref, "Resources", f"{resources} 0 R")
    return objects


def apply_images(page: pymupdf.Page, edits: list[Edit], back: pymupdf.Matrix, place) -> pymupdf.Page:
    """Mueve, cambia o quita imágenes de la página. Lo movido queda encima del resto,
    salvo las que hacen de fondo, que se quedan donde estaban en el orden de dibujo."""
    doc, seen = page.parent, ~back
    direct = _direct_images(page)
    drawn = [i for i in page.get_image_info(xrefs=True) if i["xref"] in direct]
    todo: dict[int, Edit] = {}
    for e in edits:
        near = [(sum(abs(a - b) for a, b in zip((pymupdf.Rect(i["bbox"]) * seen).normalize(), e.origin)), n)
                for n, i in enumerate(drawn) if n not in todo]
        if near and min(near)[0] < 4:
            todo[min(near)[1]] = e
    if not todo:
        return page
    page.wrap_contents()
    objects = _own_resources(page)
    empty = doc.get_new_xref()
    doc.update_object(empty, "<</Type/XObject/Subtype/Form/BBox[0 0 1 1]>>")
    doc.update_stream(empty, b" ")
    flip = page.transformation_matrix  # de coordenadas PDF a las de PyMuPDF
    commands, pictures = [], []
    touched = {drawn[n]["xref"] for n in todo}
    for xref in touched:
        for name in direct[xref]:
            doc.xref_set_key(objects, name, f"{empty} 0 R")
    for n, info in enumerate(drawn):
        if info["xref"] not in touched:
            continue
        m = pymupdf.Matrix(info["transform"])
        e = todo.get(n)
        if e and (not e.rects or e.path):
            if e.rects:
                pictures.append(e)
            continue
        if e:
            a = (pymupdf.Rect(e.origin) * back).normalize()
            b = (pymupdf.Rect(e.rects[0]) * back).normalize()
            m = m * pymupdf.Matrix(1, 0, 0, 1, -a.x0, -a.y0) * pymupdf.Matrix(b.width / a.width, b.height / a.height) \
                * pymupdf.Matrix(1, 0, 0, 1, b.x0, b.y0)
        # `transform` lleva el cuadrado unidad con la y hacia abajo; una imagen PDF la tiene hacia arriba.
        cm = pymupdf.Matrix(1, 0, 0, -1, 0, 1) * m * ~flip
        old = pymupdf.Matrix(1, 0, 0, -1, 0, 1) * pymupdf.Matrix(info["transform"]) * ~flip
        names, box = direct[info["xref"]], pymupdf.Rect(info["bbox"])
        if e and len(names) == 1 and sum(i["xref"] == info["xref"] for i in drawn) == 1 \
                and abs(old.a * old.d - old.b * old.c) > 1e-6 and abs(box) > 0.5 * abs(page.rect):
            # Un envoltorio con el mismo nombre se dibuja en el lugar de la imagen.
            wrap = doc.get_new_xref()
            t = cm * ~old
            corners = pymupdf.Rect(0, 0, 1, 1) * t
            doc.update_object(wrap, f"<</Type/XObject/Subtype/Form/BBox[{' '.join(f'{v:.6f}' for v in corners)}]"
                                    f"/Resources<</XObject<</I {info['xref']} 0 R>>>>>>")
            doc.update_stream(wrap, f"q {' '.join(f'{v:.6f}' for v in t)} cm /I Do Q".encode())
            doc.xref_set_key(objects, names[0], f"{wrap} 0 R")
            continue
        name = f"euaImg{n}x{info['xref']}"
        doc.xref_set_key(objects, name, f"{info['xref']} 0 R")
        commands.append(f"q {' '.join(f'{v:.5f}' for v in cm)} cm /{name} Do Q")
    if commands:
        stream = doc.get_new_xref()
        doc.update_object(stream, "<<>>")
        doc.update_stream(stream, "\n".join(commands).encode())
        doc.xref_set_key(page.xref, "Contents",
                         "[" + " ".join(f"{x} 0 R" for x in (*page.get_contents(), stream)) + "]")
    page = doc.reload_page(page)
    for e in pictures:
        with pymupdf.open() as layer:
            w, h = e.rects[0][2] - e.rects[0][0], e.rects[0][3] - e.rects[0][1]
            if e.turn % 180:
                w, h = h, w
            sheet = layer.new_page(width=w, height=h)
            sheet.insert_image(sheet.rect, filename=e.path, keep_proportion=False)
            place(page, (pymupdf.Rect(e.rects[0]) * back).normalize(), layer, e.turn)
    return page


# --- censura ------------------------------------------------------------------------

_HIDDEN_TEXT = re.compile(rb"/(?:ActualText|Alt|E)\s*(?:\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>)", re.S)


class RedactionError(Exception):
    pass


def redact(page: pymupdf.Page, rects: list[Rect], back: pymupdf.Matrix) -> bool:
    """Elimina todo lo que haya bajo las cajas y las pinta de negro.
    Devuelve True si ha quitado campos de formulario."""
    doc = page.parent
    boxes = [(pymupdf.Rect(r) * back).normalize() for r in rects]

    def under(rect) -> bool:
        rect = pymupdf.Rect(rect)
        return any(rect.intersects(b) for b in boxes)

    def run(areas, **what) -> None:
        for a in areas:
            page.add_redact_annot(a, fill=False, cross_out=False)
        page.apply_redactions(**what)

    fields = False
    for annot in [a for a in page.annots() if under(a.rect)]:
        _wipe(doc, annot.xref, "Popup")
        page.delete_annot(annot)
    for widget in [w for w in page.widgets() if under(w.rect)]:
        fields = True
        _drop_widget(doc, page, widget.xref)
    if fields:
        page = doc.reload_page(page)
    for link in [x for x in page.get_links() if under(x["from"])]:
        page.delete_link(link)

    images, art = pymupdf.PDF_REDACT_IMAGE_PIXELS, pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED
    run(boxes, images=images, graphics=art, text=pymupdf.PDF_REDACT_TEXT_NONE)
    # Letras convertidas en curvas y dibujos a medio tapar: quitarlos enteros. Los fondos
    # y marcos rectangulares se dejan, porque no contienen información.
    # (El margen cubre los picos de las esquinas, hasta diez veces el grosor del trazo.)
    partial = [d["rect"] + tuple(k * (2 + 10.5 * (d.get("width") or 0)) for k in (-1, -1, 1, 1))
               for d in page.get_drawings() if under(d["rect"]) and (len(d["items"]) > 12 or any(i[0] == "c" for i in d["items"]))]
    if partial:
        run(partial, images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=art, text=pymupdf.PDF_REDACT_TEXT_NONE)
    # Las cajas de dos líneas seguidas se solapan un poco: se encoge para no borrar la vecina.
    inner = [b + (0.1, min(b.height * 0.12, 2), -0.1, -min(b.height * 0.12, 2)) for b in boxes]
    run(inner, images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE)

    # Copias del texto que no se ven: textos alternativos y datos privados de otros programas.
    for xref in {*page.get_contents(), *(x[0] for x in page.get_xobjects())}:
        data = doc.xref_stream(xref)
        if data and _HIDDEN_TEXT.search(data):
            doc.update_stream(xref, _HIDDEN_TEXT.sub(b"", data))
    _clean_properties(doc, page)
    for key in ("PieceInfo", "Metadata", "Thumb"):
        doc.xref_set_key(page.xref, key, "null")
    page = doc.reload_page(page)

    for b in inner:
        if any(pymupdf.Rect(w[:4]).intersects(b) and _really(page, b) for w in page.get_text("words", clip=b)):
            raise RedactionError
    shape = page.new_shape()
    for b in boxes:
        shape.draw_rect(b)
    shape.finish(color=None, fill=(0, 0, 0), width=0)
    shape.commit()
    return fields


def _really(page: pymupdf.Page, box: pymupdf.Rect) -> bool:
    """¿Hay algún carácter, no solo la caja de su palabra, dentro de la zona?"""
    for block in page.get_text("rawdict", clip=box)["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                for ch in span["chars"]:
                    r = pymupdf.Rect(ch["bbox"])
                    if not ch["c"].isspace() and box.contains((r.tl + r.br) / 2):
                        return True
    return False


def _wipe(doc: pymupdf.Document, xref: int, *children: str) -> None:
    for key in children:
        kind, value = doc.xref_get_key(xref, key)
        if kind == "xref":
            doc.update_object(int(value.split()[0]), "<<>>")
    for key in ("Contents", "RC", "T", "Subj", "AP"):
        doc.xref_set_key(xref, key, "null")


def _drop_widget(doc: pymupdf.Document, page: pymupdf.Page, xref: int) -> None:
    """Quita el campo de la página y de su grupo, con el valor que contenía."""
    kind, parent = doc.xref_get_key(xref, "Parent")
    child = xref
    while kind == "xref":
        node = int(parent.split()[0])
        kids = [int(x) for x in re.findall(r"(\d+) 0 R", doc.xref_get_key(node, "Kids")[1])]
        left = [k for k in kids if k != child]
        doc.xref_set_key(node, "Kids", "[" + " ".join(f"{k} 0 R" for k in left) + "]")
        kind, parent = doc.xref_get_key(node, "Parent")
        if left:
            break
        doc.update_object(node, "<<>>")
        child = node
    array = doc.xref_get_key(page.xref, "Annots")
    text = doc.xref_object(int(array[1].split()[0])) if array[0] == "xref" else array[1]
    keep = [x for x in re.findall(r"(\d+) 0 R", text) if int(x) != xref]
    doc.xref_set_key(page.xref, "Annots", "[" + " ".join(f"{x} 0 R" for x in keep) + "]")
    doc.update_object(xref, "<<>>")


def _clean_properties(doc: pymupdf.Document, page: pymupdf.Page) -> None:
    kind, value = doc.xref_get_key(page.xref, "Resources/Properties")
    text = doc.xref_object(int(value.split()[0])) if kind == "xref" else value if kind == "dict" else ""
    for x in re.findall(r"(\d+) 0 R", text):
        for key in ("ActualText", "Alt", "E"):
            if doc.xref_get_key(int(x), key)[0] != "null":
                doc.xref_set_key(int(x), key, "null")
