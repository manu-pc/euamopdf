"""Reconocimiento de texto con el Tesseract instalado en el sistema.

El resultado es una capa de texto invisible por página, que se añade como una edición
más: se puede deshacer y la página se ve igual."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from xml.etree import ElementTree

import pymupdf

from . import engine
from .document import PageRef, Source
from .edits import Edit
from .engine import PdfError
from .progress import report

DPI = 300
NAMES = {"spa": "Español", "glg": "Galego", "eng": "Inglés", "cat": "Catalán", "eus": "Euskera", "por": "Portugués",
         "fra": "Francés", "ita": "Italiano", "deu": "Alemán", "lat": "Latín"}
MISSING = ("Para reconocer texto hace falta tener instalado Tesseract, por ejemplo con:\n\n"
           "sudo apt install tesseract-ocr tesseract-ocr-spa tesseract-ocr-glg")
_LINES = ("ocr_line", "ocr_caption", "ocr_header", "ocr_textfloat")
_CONTENT = ("retext", "reimage", "redact")


def languages() -> list[str]:
    """Idiomas instalados; vacío si no hay Tesseract."""
    exe = shutil.which("tesseract")
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = [x.strip() for x in (out.stdout or out.stderr).splitlines()[1:]]
    order = list(NAMES)
    return sorted((x for x in found if x and x not in ("osd", "equ") and "/" not in x),
                  key=lambda x: (order.index(x) if x in order else len(order), x))


def _needs(page: pymupdf.Page) -> bool:
    """Parece escaneada: casi sin texto, o una imagen grande con solo algún sello o pie."""
    words = len(page.get_text("words"))
    images = [pymupdf.Rect(i["bbox"]) & page.rect for i in page.get_image_info()]
    if words < 10:
        return bool(images) or len(page.get_drawings()) > 20
    return words < 60 and any(abs(r) > 0.6 * abs(page.rect) for r in images)


def _picture(page: pymupdf.Page, rotation: int, path: str) -> int:
    """Imagen de la página como se ve, sin el texto que ya se puede seleccionar. Devuelve los ppp."""
    scale = min(DPI / 72, (engine.MAX_PIXELS / abs(page.rect)) ** 0.5, 32000 / max(page.rect.br))
    m = pymupdf.Matrix(scale, scale).prerotate(rotation)
    known = [pymupdf.Rect(w[:4]) * page.rotation_matrix * m for w in page.get_text("words")]
    pix = page.get_pixmap(matrix=m, colorspace=pymupdf.csGRAY, alpha=False)
    origin = (page.rect * m).tl
    for r in known:
        pix.set_rect((r + (-origin.x, -origin.y, -origin.x, -origin.y)).irect + (pix.x, pix.y, pix.x, pix.y), (255,))
    pix.set_dpi(round(scale * 72), round(scale * 72))
    pix.save(path)
    return round(scale * 72)


def _tesseract(image: str, dpi: int, langs: str, auto: bool) -> str:
    base = image.removesuffix(".png")
    try:
        done = subprocess.run(
            [shutil.which("tesseract"), image, base, "-l", langs, "--dpi", str(dpi), "--psm", "1" if auto else "3",
             "-c", "textonly_pdf=1", "pdf", "hocr"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    except subprocess.TimeoutExpired as e:
        raise PdfError("El reconocimiento de una página ha tardado demasiado.") from e
    os.unlink(image)
    if done.returncode or not os.path.exists(base + ".pdf"):
        raise PdfError("Tesseract no ha podido leer una página: " + (done.stderr.strip().splitlines() or ["error"])[-1])
    _exact(base + ".pdf", base + ".hocr", 72 / dpi)
    return base + ".pdf"


def _exact(pdf: str, hocr: str, k: float) -> None:
    """Recoloca las palabras de la capa de Tesseract, que las hace más cortas de lo que se ven:
    al censurar una quedaría a la vista su última letra. Se conserva su fuente, sin dibujo."""
    out = []
    for line in ElementTree.parse(hocr).getroot().iter():
        words = [w for w in line.iter() if w.get("class") == "ocrx_word"] if line.get("class") in _LINES else ()
        if not words:
            continue
        angle = re.search(r"textangle (\d+)", line.get("title", ""))
        turn = round(int(angle[1]) / 90) * 90 % 360 if angle else 0
        lx0, ly0, lx1, ly1 = _bbox(line)
        for w in words:
            text = unicodedata.normalize("NFC", "".join(w.itertext()).strip())
            data = text.encode("utf-16-be")
            if not text or len(data) != 2 * len(text):  # fuera del plano básico no hay letras corrientes
                continue
            x0, y0, x1, y1 = _bbox(w)
            # A lo ancho, la palabra; a lo alto, la línea entera, para que casen al seleccionar.
            if turn % 180:
                length, size = y1 - y0, lx1 - lx0
            else:
                length, size = x1 - x0, ly1 - ly0
            if length < 1 or size < 1:
                continue
            way, x, y = {0: ("1 0 0 1", x0, ly1), 90: ("0 1 -1 0", lx1, y1),
                         180: ("-1 0 0 -1", x1, ly0), 270: ("0 -1 1 0", lx0, y0)}[turn]
            out.append((way, x * k, y * k, size * k, 100 * length / (size * 0.5 * len(text)), data.hex()))
    with pymupdf.open(pdf) as doc:
        page = doc[0]
        font, height = page.get_fonts()[0][4] if page.get_fonts() else "", page.rect.height
        body = "".join(f"/{font} {size:.2f} Tf {wide:.2f} Tz {way} {x:.2f} {height - y:.2f} Tm <{text}> Tj\n"
                       for way, x, y, size, wide, text in out) if font else ""
        first, *rest = page.get_contents()
        doc.update_stream(first, f"BT 3 Tr\n{body}ET".encode())
        for xref in rest:
            doc.update_stream(xref, b" ")
        doc.saveIncr()


def _bbox(node) -> tuple[int, ...]:
    return tuple(map(int, re.search(r"bbox (\d+) (\d+) (\d+) (\d+)", node.get("title", "")).groups()))


def recognise(refs: Sequence[tuple[int, PageRef]], sources: dict[int, Source], langs: Sequence[str], out: str,
              only_scanned: bool = True) -> dict[int, Edit]:
    """{fila: capa de texto} de las páginas en las que se ha encontrado algo. Las capas van en `out`."""
    exe = shutil.which("tesseract")
    if not exe:
        raise PdfError(MISSING)
    listed = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=10)
    auto = "osd" in (listed.stdout + listed.stderr).split()
    result: dict[int, Edit] = {}
    jobs = max(1, min(4, (os.cpu_count() or 2) // 2))
    with pymupdf.open() as layers, tempfile.TemporaryDirectory() as work, ThreadPoolExecutor(jobs) as pool:
        for start in range(0, len(refs), jobs):
            report(start, len(refs))
            running = []
            for row, ref in refs[start:start + jobs]:
                if ref.source is None:
                    continue
                edits = tuple(e for e in ref.edits if e.kind in _CONTENT)
                with engine.edited(sources[ref.source], ref.index, edits) as page:
                    if only_scanned and not _needs(page):
                        continue
                    image = os.path.join(work, f"{row}.png")
                    dpi = _picture(page, ref.rotation, image)
                running.append((row, ref, pool.submit(_tesseract, image, dpi, "+".join(langs), auto)))
            for row, ref, job in running:
                path = job.result()
                with pymupdf.open(path) as found:
                    if found[0].get_text().strip():
                        layers.insert_pdf(found)
                        result[row] = Edit("ocr", ((0.0, 0.0, *ref.size),), turn=ref.rotation, path=out,
                                           page=(None, len(layers) - 1))
                os.unlink(path)
        if result:
            layers.save(out, garbage=4, deflate=True)
    return result
