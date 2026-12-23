"""Conversiones. Como engine.py, se ejecuta en un proceso aparte."""
from __future__ import annotations

import io
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import warnings
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pymupdf

from .document import Content
from .engine import MAX_PIXELS, OutputFolder, PdfError, _font, atomic_output, check_output, compose, encryption
from .progress import report

IMAGES = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif")
OFFICE = (".docx", ".doc", ".odt", ".rtf", ".pptx", ".ppt", ".odp", ".xlsx", ".xls", ".ods")
A4 = (595.0, 842.0)

# --- entrada: imágenes y documentos de oficina ---------------------------------


def image_to_pdf(path: str, out: str) -> bool:
    """Una página por imagen, recortada a su proporción y como mucho A4.
    Los JPEG se incrustan tal cual, sin recomprimir."""
    from PIL import Image, ImageOps, ImageSequence

    try:
        with Image.open(path) as im, pymupdf.open() as doc:
            multi = im.format == "TIFF"
            for frame in ImageSequence.Iterator(im) if multi else [im]:
                turn = {1: 0, 3: 180, 6: 90, 8: 270}.get(frame.getexif().get(0x0112, 1))
                w, h = frame.size
                if turn in (90, 270):
                    w, h = h, w
                box = A4 if h >= w else A4[::-1]
                k = min(box[0] / w, box[1] / h)
                page = doc.new_page(width=w * k, height=h * k)
                if im.format == "JPEG" and turn is not None:
                    page.insert_image(page.rect, filename=path, rotate=-turn % 360)
                    continue
                still = ImageOps.exif_transpose(frame)
                if still.mode not in ("1", "L", "LA", "RGB", "RGBA"):
                    still = still.convert("RGBA" if "transparency" in still.info else "RGB")
                data = io.BytesIO()
                still.save(data, "PNG")
                page.insert_image(page.rect, stream=data.getvalue())
            doc.save(out, garbage=3, deflate=True)
        return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise PdfError("No se puede leer la imagen: está dañada o es demasiado grande.") from e


# Impide que un documento cargue imágenes o datos enlazados por internet y que ejecute macros.
_LO_CONFIG = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""


def _isolated() -> list[str]:
    """Prefijo que ejecuta un programa sin acceso a la red, si el sistema lo permite."""
    cmd = ["unshare", "--user", "--map-root-user", "--net", "--"]
    try:
        ok = subprocess.run([*cmd, "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    return cmd if ok else []


def office_to_pdf(path: str, out: str) -> bool:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise PdfError("Para abrir documentos de oficina hace falta tener instalado LibreOffice.")
    with tempfile.TemporaryDirectory() as work:
        user = Path(work, "perfil", "user")
        user.mkdir(parents=True)
        (user / "registrymodifications.xcu").write_text(_LO_CONFIG)
        try:
            subprocess.run(
                [*_isolated(), soffice, f"-env:UserInstallation={Path(work, 'perfil').as_uri()}", "--headless",
                 "--norestore", "--convert-to", "pdf", "--outdir", work, os.path.abspath(path)],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=600)
        except subprocess.TimeoutExpired as e:
            raise PdfError("LibreOffice ha tardado demasiado en convertir el documento.") from e
        result = Path(work, Path(path).stem + ".pdf")
        if not result.exists():
            raise PdfError("LibreOffice no ha podido convertir el documento: puede estar dañado o protegido.")
        shutil.move(result, out)
        return True


# --- salida -----------------------------------------------------------------------


def to_images(content: Content, folder: str, names: list[str], fmt: str, dpi: int) -> list[str]:
    with OutputFolder(folder) as out, tempfile.TemporaryDirectory() as work:
        pdf = os.path.join(work, "doc.pdf")
        compose(replace(content, protection=None), pdf)
        with pymupdf.open(pdf) as doc:
            for i, page in enumerate(doc):
                report(i, len(doc))
                if page.rect.width * page.rect.height * (dpi / 72) ** 2 > 400_000_000:
                    raise PdfError(f"La página {names[i]} es demasiado grande para {dpi} ppp.")
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                path = out.new(names[i], f".{fmt}")
                pix.save(path, jpg_quality=90) if fmt == "jpg" else pix.save(path)
        return out.publish()


def pictures(content: Content, rows: list[int], dpi: int, folder: str) -> list[str]:
    """Páginas en PNG, para imprimirlas."""
    paths, pdf = [], os.path.join(folder, "doc.pdf")
    compose(replace(content, protection=None), pdf)
    with pymupdf.open(pdf) as doc:
        for n, row in enumerate(rows):
            report(n, len(rows))
            page = doc[row]
            scale = min(dpi / 72, (MAX_PIXELS / abs(page.rect)) ** 0.5)
            path = os.path.join(folder, f"{n}.png")
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            pix.set_dpi(round(scale * 72), round(scale * 72))
            pix.save(path)
            paths.append(path)
    return paths


# nivel: (ppp máximos, calidad JPEG)
LEVELS = {"alta": (200, 85), "media": (150, 70), "baja": (100, 50)}


def compress(content: Content, target: str, level: str) -> tuple[int, int]:
    """Devuelve (tamaño sin comprimir, tamaño final). Nunca deja un fichero mayor."""
    dpi, quality = LEVELS[level]
    with atomic_output(target) as tmp, tempfile.TemporaryDirectory() as work:
        plain, small = os.path.join(work, "a.pdf"), os.path.join(work, "b.pdf")
        compose(replace(content, protection=None), plain)
        before = os.path.getsize(plain)
        lock = encryption(content.protection)
        with pymupdf.open(plain) as doc:
            _shrink_images(doc, dpi, quality)
            doc.subset_fonts()
            doc.save(small, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, use_objstms=1, **lock)
        after = os.path.getsize(small)
        if after < before:
            shutil.copyfile(small, tmp)
        else:
            compose(content, tmp)
            after = before
        check_output(tmp, len(content.pages), content.protection)
    return before, after


def flatten(content: Content, target: str) -> bool:
    """Campos y anotaciones pasan a ser contenido fijo de la página."""
    with atomic_output(target) as tmp, tempfile.TemporaryDirectory() as work:
        plain = os.path.join(work, "a.pdf")
        compose(replace(content, protection=None), plain)
        with pymupdf.open(plain) as doc:
            doc.bake()
            doc.save(tmp, garbage=3, deflate=True, **encryption(content.protection))
        check_output(tmp, len(content.pages), content.protection)
    return True


_PDFA = """%!
/ICCProfile ({icc}) def
[/_objdef {{icc_PDFA}} /type /stream /OBJ pdfmark
[{{icc_PDFA}} <</N 3>> /PUT pdfmark
[{{icc_PDFA}} ICCProfile (r) file /PUT pdfmark
[/_objdef {{OutputIntent_PDFA}} /type /dict /OBJ pdfmark
[{{OutputIntent_PDFA}} <</Type /OutputIntent /S /GTS_PDFA1 /DestOutputProfile {{icc_PDFA}}
  /OutputConditionIdentifier (sRGB)>> /PUT pdfmark
[{{Catalog}} <</OutputIntents [{{OutputIntent_PDFA}}]>> /PUT pdfmark
"""


def to_pdfa(content: Content, target: str) -> bool:
    """PDF/A-2b con Ghostscript. Campos y anotaciones pasan a ser contenido fijo y no puede llevar contraseña."""
    from PIL import ImageCms

    gs = shutil.which("gs")
    if not gs:
        raise PdfError("Para crear PDF/A hace falta tener instalado Ghostscript, por ejemplo con:\n\n"
                       "sudo apt install ghostscript")
    with atomic_output(target) as tmp, tempfile.TemporaryDirectory() as work:
        plain, icc, prolog, out = (os.path.join(work, n) for n in ("a.pdf", "srgb.icc", "def.ps", "b.pdf"))
        flatten(replace(content, protection=None), plain)
        Path(icc).write_bytes(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
        Path(prolog).write_text(_PDFA.format(icc=icc))
        lossless = [f"-d{a}{k}Images{b}" for k in ("Color", "Gray") for a, b in (("Downsample", "=false"), ("AutoFilter", "=false"))]
        try:
            done = subprocess.run(
                [*_isolated(), gs, "-dSAFER", f"--permit-file-read={icc}", "-dBATCH", "-dNOPAUSE", "-dNOOUTERSAVE", "-q",
                 "-sDEVICE=pdfwrite", "-dPDFA=2", "-dPDFACompatibilityPolicy=1", "-sColorConversionStrategy=RGB",
                 *lossless, "-dDownsampleMonoImages=false", "-dColorImageFilter=/FlateEncode", "-dGrayImageFilter=/FlateEncode",
                 "-dAutoRotatePages=/None", f"-sOutputFile={out}", prolog, plain],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=1800, cwd=work)
        except subprocess.TimeoutExpired as e:
            raise PdfError("Ghostscript ha tardado demasiado.") from e
        if done.returncode or not os.path.exists(out):
            raise PdfError("Ghostscript no ha podido convertir el documento.")
        with pymupdf.open(out) as doc:  # si algo no cabe en la norma, Ghostscript escribe un PDF normal
            if "pdfaid" not in doc.get_xml_metadata() or "reverting to normal" in (done.stdout + done.stderr).lower():
                raise PdfError("El documento tiene elementos que no admite PDF/A. No se ha guardado nada.")
        shutil.copyfile(out, tmp)
        check_output(tmp, len(content.pages))
    return True


def _shrink_images(doc: pymupdf.Document, dpi: int, quality: int) -> None:
    """Reduce cada imagen solo si sale ganando. (Document.rewrite_images de PyMuPDF
    llega a aumentar el tamaño cuando los JPEG ya venían comprimidos.)"""
    from PIL import Image

    shown: dict[int, tuple[float, float]] = {}  # mayor tamaño, en puntos, con que se ve cada imagen
    for i, page in enumerate(doc):
        report(i, 2 * len(doc))
        for info in page.get_image_info(xrefs=True):
            a, b, c, d = info["transform"][:4]
            w, h = shown.get(info["xref"], (0, 0))
            shown[info["xref"]] = max(w, math.hypot(a, b)), max(h, math.hypot(c, d))
    shown.pop(0, None)
    for n, (xref, (w, h)) in enumerate(shown.items()):
        report(len(shown) + n, 2 * len(shown))

        def key(name: str) -> str:
            return doc.xref_get_key(xref, name)[1]
        if key("ImageMask") == "true" or key("Mask") != "null" or key("BitsPerComponent") == "1":
            continue
        kind, mask = doc.xref_get_key(xref, "SMask")
        if kind == "xref" and doc.xref_get_key(int(mask.split()[0]), "Matte")[0] != "null":
            continue
        try:
            pix = pymupdf.Pixmap(doc, xref)
            if pix.colorspace is None or pix.width * pix.height > 100_000_000:
                continue
            if pix.colorspace.n not in (1, 3):  # CMYK: convertir cambiaría los colores de imprenta
                continue
            if pix.alpha:
                pix = pymupdf.Pixmap(pix, 0)
            im = Image.frombytes("L" if pix.n == 1 else "RGB", (pix.width, pix.height), pix.samples)
        except Exception:  # imagen rara o dañada: se deja como está
            continue
        k = max(w / 72 * dpi / im.width, h / 72 * dpi / im.height)
        if k < 0.95:
            im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.Resampling.LANCZOS)
        data = io.BytesIO()
        im.save(data, "JPEG", quality=quality, optimize=True)
        # Capturas y dibujos sin pérdida: solo compensa ensuciarlos si se gana mucho.
        gain = 0.9 if "DCTDecode" in key("Filter") else 0.5
        if len(data.getvalue()) > gain * len(doc.xref_stream_raw(xref)):
            continue
        doc.update_stream(xref, data.getvalue(), compress=False)
        for name, value in (("Filter", "/DCTDecode"), ("DecodeParms", "null"), ("Decode", "null"),
                            ("Width", str(im.width)), ("Height", str(im.height)), ("BitsPerComponent", "8"),
                            ("ColorSpace", "/DeviceGray" if im.mode == "L" else "/DeviceRGB")):
            doc.xref_set_key(xref, name, value)


def to_docx(content: Content, target: str, editable: bool) -> dict[str, list[int]]:
    """Devuelve las páginas (desde 1) que van como imagen, que no tienen texto o a las que
    les falta parte de él en el resultado."""
    with atomic_output(target) as tmp, tempfile.TemporaryDirectory() as work:
        pdf = os.path.join(work, "doc.pdf")
        compose(replace(content, protection=None), pdf)
        if editable:
            return _editable_docx(pdf, tmp)
        _picture_docx(pdf, tmp)
        return {"imagen": [], "sin_texto": [], "incompletas": [], "reconocidas": []}


def _page_picture(page: pymupdf.Page) -> io.BytesIO:
    return io.BytesIO(page.get_pixmap(dpi=200, alpha=False).tobytes("jpg", jpg_quality=88))


def _picture_docx(pdf: str, out: str) -> None:
    import docx
    from docx.enum.section import WD_ORIENT, WD_SECTION
    from docx.shared import Pt

    result = docx.Document()
    with pymupdf.open(pdf) as doc:
        for i, page in enumerate(doc):
            report(i, len(doc))
            section = result.sections[0] if i == 0 else result.add_section(WD_SECTION.NEW_PAGE)
            w, h = page.rect.width, page.rect.height
            section.orientation = WD_ORIENT.LANDSCAPE if w > h else WD_ORIENT.PORTRAIT
            section.page_width, section.page_height = Pt(w), Pt(h)
            for side in ("left_margin", "right_margin", "top_margin", "bottom_margin",
                         "header_distance", "footer_distance"):
                setattr(section, side, 0)
            if i:  # el salto de sección va en el párrafo de la imagen anterior, sin párrafo extra
                extra = result.paragraphs[-1]._p
                extra.getprevious().get_or_add_pPr().append(extra.pPr.sectPr)
                extra.getparent().remove(extra)
            p = result.add_paragraph()
            p.paragraph_format.space_before = p.paragraph_format.space_after = 0
            p.paragraph_format.line_spacing = 1
            # Un poco menor que la página para que la línea no salte a otra.
            p.add_run().add_picture(_page_picture(page), height=Pt(h - 6))
    result.save(out)


def _editable_docx(pdf: str, out: str) -> dict[str, list[int]]:
    logging.disable(logging.CRITICAL)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from pdf2docx import Converter
    import docx
    from docx.oxml.ns import qn
    from docx.shared import Pt

    # Lo escrito como anotación o en campos de formulario pasa a ser contenido;
    # si no, pdf2docx lo ignora.
    flat = pdf + ".plano"
    with pymupdf.open(pdf) as src:
        src.bake()
        recognised = _show_recognised(src)
        src.save(flat)
    pdf = flat

    with pymupdf.open(pdf, filetype="pdf") as src:
        no_text = [i + 1 for i, p in enumerate(src) if not p.get_text().strip()]
        as_picture: list[int] = []
        converter = Converter(pdf)
        try:
            settings = converter.default_settings
            total = len(src)
            report(0, total)
            converter.load_pages()
            converter.parse_document(**settings)
            result = docx.Document()
            for i, page in enumerate(converter.pages):
                try:
                    page.parse(**settings)
                    page.make_docx(result)
                except Exception:  # la página no se pierde: va como imagen
                    as_picture.append(i + 1)
                    section = result.sections[-1]
                    room = section.page_width - section.left_margin - section.right_margin
                    r = src[i].rect
                    tall = section.page_height - section.top_margin - section.bottom_margin - Pt(24)
                    result.add_picture(_page_picture(src[i]), width=int(min(room, tall * r.width / r.height)))
                report(i + 1, total)
        finally:
            converter.close()
        words = [Counter(_words(p.get_text())) for p in src]
    _restore_structure(result)
    result.save(out)
    # Comprobación: ¿está en el DOCX todo el texto del PDF?
    left = Counter(_words("\n".join("".join(t.itertext()) for t in result.element.body.iter(qn("w:p")))))
    incomplete = []
    for i, page_words in enumerate(words, 1):
        missing = page_words - left
        left -= page_words
        if i not in as_picture and missing.total() > 0.02 * page_words.total():
            incomplete.append(i)
    return {"imagen": as_picture, "sin_texto": [n for n in no_text if n not in as_picture],
            "incompletas": incomplete, "reconocidas": recognised}


def _show_recognised(doc: pymupdf.Document) -> list[int]:
    """Páginas escaneadas con texto reconocido: se cambian por ese texto a la vista, que es
    lo que se quiere editar. La imagen del escaneado se pierde. Devuelve cuáles (desde 1)."""
    changed = []
    for i in range(len(doc)):
        page = doc[i]
        lines = [x for b in page.get_text("dict")["blocks"] for x in b.get("lines", ())]
        hidden = [x for x in lines if all(not s.get("alpha", 255) for s in x["spans"])]
        count = [sum(len(s["text"]) for x in group for s in x["spans"]) for group in (lines, hidden)]
        if not count[1] or count[1] < 0.6 * count[0]:
            continue
        page.remove_rotation()
        lines = [x for b in page.get_text("dict")["blocks"] for x in b.get("lines", ()) if x["dir"][0] > 0.99]
        if not lines:
            continue
        sizes = sorted((x["bbox"][3] - x["bbox"][1]) * 0.8 for x in lines)
        usual = sizes[len(sizes) // 2]
        new = doc.new_page(i, width=page.rect.width, height=page.rect.height)
        writer = pymupdf.TextWriter(new.rect)
        for x in lines:
            text = "".join(s["text"] for s in x["spans"]).strip()
            x0, y0, x1, y1 = x["bbox"]
            size = (y1 - y0) * 0.8
            size = round(usual if abs(size - usual) < 0.3 * usual else size)
            if text and size:
                font = _font(text)
                size = min(size, (x1 - x0) * 1.05 / max(font.text_length(text, 1), 0.01))
                writer.append((x0, y1 - (y1 - y0) * 0.22), text, font=font, fontsize=size)
        writer.write_text(new)
        doc.delete_page(i + 1)
        changed.append(i + 1)
    return changed


def _words(text: str) -> list[str]:
    # Por letras y no por palabras: los cortes de línea y las ligaduras cambian las palabras.
    return [c for c in unicodedata.normalize("NFKC", text) if c.isalnum()]


_BULLET = re.compile(r"^[\s\u200b]*[•●○◦■□▪▫‣⁃➢➤✓✔\uf0b7\uf0a7\uf0d8\uf0fc][\s\u200b]*")


def _restore_structure(doc) -> None:
    """pdf2docx deja todo en estilo Normal: recupera listas y títulos."""
    from docx.oxml.ns import qn
    from docx.shared import Pt
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = doc.element.body

    # Con altura fija, el texto que no cabe por usar otra fuente quedaría oculto.
    for height in body.iter(qn("w:trHeight")):
        if height.get(qn("w:hRule")) == "exact":
            height.set(qn("w:hRule"), "atLeast")

    # Listas que han salido como tabla de una fila: [viñetas | textos].
    for tbl in list(body.iterchildren(qn("w:tbl"))):
        table = Table(tbl, doc)
        if len(table.columns) != 2 or not all(_only_bullets(r.cells[0].text) for r in table.rows):
            continue
        for row in table.rows:
            wanted = len(row.cells[0].text.split())
            lines = [x.strip() for x in row.cells[1].text.split("\n") if x.strip()]
            source = next((r for p in row.cells[1].paragraphs for r in p.runs if r.text.strip()), None)
            if wanted != len(lines):  # no se sabe qué línea es de cada viñeta: una lista por párrafo
                lines = [" ".join(x.split()) for x in (p.text for p in row.cells[1].paragraphs) if x.strip()]
            for line in lines:
                p = doc.add_paragraph(style="List Bullet")
                run = p.add_run(line)
                if source is not None:
                    run.font.size, run.font.name, run.bold = source.font.size, source.font.name, source.bold
                tbl.addprevious(p._p)
        body.remove(tbl)

    # Varias viñetas en un mismo párrafo, separadas por saltos de línea.
    for element in list(body.iterchildren(qn("w:p"))):
        p = Paragraph(element, doc)
        again = True
        while again:
            again = False
            runs = p.runs
            for i in range(1, len(runs) - 1):
                if runs[i].text == "\n" and _BULLET.match(runs[i + 1].text):
                    _split_before(p, runs[i - 1]._r)
                    again = True
                    break

    paragraphs = [Paragraph(p, doc) for p in body.iterchildren(qn("w:p"))]
    sizes: Counter[float] = Counter()
    for p in paragraphs:
        for r in p.runs:
            if r.font.size:
                sizes[r.font.size.pt] += len(r.text.strip())
    if not sizes:
        return
    normal = sizes.most_common(1)[0][0]

    def is_big(run) -> bool:
        return bool(run.font.size) and run.font.size.pt >= normal * 1.15

    headings: list[tuple[Paragraph, float]] = []
    for p in paragraphs:
        if _BULLET.match(p.text) and _BULLET.sub("", p.text).strip():
            _to_bullet(p)
            continue
        if p.style.name != "Normal":
            continue
        runs = [r for r in p.runs if r.text.strip()]
        if not runs or not is_big(runs[0]):
            continue
        last = 0
        while last + 1 < len(runs) and is_big(runs[last + 1]):
            last += 1
        if last + 1 < len(runs):  # título pegado al párrafo siguiente
            following = runs[last + 1]._r
            gap = runs[last]._r.getnext()
            broken = "\n" in runs[last].text
            while gap is not None and gap is not following:
                broken |= gap.find(qn("w:br")) is not None
                gap = gap.getnext()
            if not broken:
                continue
            p = _split_before(p, runs[last]._r)
        if len(p.text.strip()) <= 150 and any(c.isalpha() for c in p.text):
            headings.append((p, max(r.font.size.pt for r in p.runs if r.font.size)))

    levels = sorted({round(s) for _, s in headings}, reverse=True)
    for n in range(1, 4):  # el aspecto lo pone cada texto; el estilo solo aporta estructura
        style = doc.styles[f"Heading {n}"]
        style.font.color.rgb = None
        style.font.bold = None
        style.paragraph_format.space_before = style.paragraph_format.space_after = Pt(0)
    for p, size in headings:
        p.style = doc.styles[f"Heading {min(levels.index(round(size)) + 1, 3)}"]


def _only_bullets(text: str) -> bool:
    parts = text.split()
    return bool(parts) and all(_BULLET.fullmatch(x) for x in parts)


def _to_bullet(p) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    left = _BULLET.match(p.text).end()
    first = True
    space = False
    for run in p.runs:
        cut = min(left, len(run.text))
        left -= cut
        text = run.text[cut:]
        # Los saltos y tabuladores internos eran la sangría de las líneas partidas.
        clean = re.sub(r"[ ]*[\t\n]+[ ]*", " ", text)
        if first or space:
            clean = clean.lstrip(" ")
        space = clean.endswith(" ") or (space and not clean)
        if clean.strip():
            first = False
        if run._r.find(qn("w:drawing")) is None and clean != run.text:
            run.text = clean
    p.style = p.part.document.styles["List Bullet"]
    fmt = p.paragraph_format
    hanging = Pt(18)
    indent = fmt.left_indent or 0
    if (fmt.first_line_indent or 0) >= 0:  # la sangría marcaba la viñeta, no el texto
        indent += hanging
    fmt.left_indent, fmt.first_line_indent = max(indent, hanging), -hanging


def _split_before(p, last_run):
    """Pasa a un párrafo nuevo, delante de `p`, todo hasta `last_run` incluido."""
    import copy

    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    new = p._p.makeelement(qn("w:p"), {})
    props = p._p.pPr
    if props is not None:
        new.append(copy.deepcopy(props))
        spacing = props.find(qn("w:spacing"))
        if spacing is not None:
            spacing.set(qn("w:before"), "0")
    p._p.addprevious(new)
    while True:
        item = next(c for c in p._p if c.tag != qn("w:pPr"))
        new.append(item)
        if item is last_run:
            break
    # Quita los saltos de línea que separaban el título del texto.
    for br in last_run.findall(qn("w:br")):
        last_run.remove(br)
    for item in [c for c in p._p if c.tag != qn("w:pPr")]:
        run_text = "".join(t.text or "" for t in item.iter(qn("w:t")))
        if run_text.strip():
            break
        p._p.remove(item)
    return Paragraph(new, p._parent)
