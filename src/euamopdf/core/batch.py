"""Procesar muchos ficheros con la misma receta, que se puede guardar en un fichero JSON."""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import convert, engine, ocr
from .document import Content, PageRef, Source
from .engine import OutputFolder, PasswordNeeded, PdfError
from .marks import SLOTS, STYLES, HeaderFooter, Marks, Watermark, resolve_all
from .progress import part

OUTPUTS = {"pdf": "PDF", "compress": "PDF comprimido", "pdfa": "PDF/A (archivo a largo plazo)", "docx": "Word (.docx)",
           "png": "Imágenes PNG", "jpg": "Imágenes JPG"}


@dataclass(frozen=True)
class Recipe:
    output: str = "pdf"
    ocr: tuple[str, ...] = ()  # idiomas; vacío, no se reconoce
    header: HeaderFooter | None = None
    watermark: Watermark | None = None
    clean: bool = False
    flatten: bool = False
    level: str = "media"
    dpi: int = 150


@dataclass(frozen=True)
class Outcome:
    path: str
    files: tuple[str, ...] = ()
    error: str = ""
    notes: str = ""


def dump(recipe: Recipe) -> str:
    return json.dumps(asdict(recipe), ensure_ascii=False, indent=2)


def load(text: str) -> Recipe:
    """La receta puede venir de otra persona: se comprueba todo."""
    try:
        data = json.loads(text)
        header, mark = data.pop("header", None), data.pop("watermark", None)
        if header:
            header["texts"] = tuple(header["texts"])
            header = HeaderFooter(**header)
            if len(header.texts) != len(SLOTS) or not all(isinstance(t, str) for t in header.texts) \
                    or header.style not in STYLES or not 1 <= float(header.size) <= 200 or not 0 <= float(header.margin) <= 500 \
                    or not isinstance(header.start, int) or not isinstance(header.skip, int):
                raise ValueError
            engine._rgb(header.color)
        if mark:
            mark = Watermark(**mark)
            if not isinstance(mark.text, str) or not 0 < float(mark.opacity) <= 1:
                raise ValueError
            engine._rgb(mark.color)
        langs = tuple(data.pop("ocr", ()))
        recipe = Recipe(**data, ocr=langs, header=header or None, watermark=mark or None)
        if recipe.output not in OUTPUTS or recipe.level not in convert.LEVELS or not isinstance(recipe.dpi, int) \
                or not 36 <= recipe.dpi <= 1200 or not all(isinstance(x, str) and x.replace("_", "").isalnum() for x in langs) \
                or not isinstance(recipe.clean, bool) or not isinstance(recipe.flatten, bool):
            raise ValueError
        return recipe
    except (ValueError, TypeError, KeyError, AttributeError, IndexError) as e:
        raise PdfError("La receta no es válida o es de una versión distinta de la aplicación.") from e


def _content(path: str, password: str = "") -> tuple[Content, engine.Info]:
    info = engine.inspect(path, password)
    pages = tuple(PageRef(1, i, s) for i, s in enumerate(info.sizes))
    return Content(pages, {1: Source(1, path, os.path.basename(path), password)}), info


def _one(path: str, recipe: Recipe, folder: str, password: str) -> Outcome:
    stem, ext = Path(path).stem, Path(path).suffix.lower()
    notes = []
    with tempfile.TemporaryDirectory() as work:
        pdf = path
        if ext in convert.IMAGES + convert.OFFICE:
            pdf = os.path.join(work, "entrada.pdf")
            (convert.image_to_pdf if ext in convert.IMAGES else convert.office_to_pdf)(path, pdf)
        elif ext != ".pdf":
            raise PdfError("Tipo de fichero no compatible.")
        content, info = _content(pdf, password if ext == ".pdf" else "")
        if info.signed:
            notes.append("tenía firmas digitales, que dejan de ser válidas")
        if info.encrypted:
            notes.append("estaba protegido y el resultado no lleva contraseña")
        if recipe.ocr:
            layers = ocr.recognise(list(enumerate(content.pages)), content.sources, recipe.ocr, os.path.join(work, "ocr.pdf"))
            content = replace(content, pages=tuple(
                replace(p, edits=(layers[i],)) if i in layers else p for i, p in enumerate(content.pages)))
        marks = Marks(recipe.header, recipe.watermark)
        content = replace(content, clean=recipe.clean, marks=tuple(resolve_all(marks, len(content.pages))))
        if recipe.flatten:
            flat = os.path.join(work, "plano.pdf")
            convert.flatten(content, flat)
            content = replace(_content(flat)[0], clean=recipe.clean)
        if recipe.output in ("png", "jpg"):
            digits = len(str(len(content.pages)))
            names = [f"{stem} {i + 1:0{digits}}" for i in range(len(content.pages))]
            return Outcome(path, tuple(convert.to_images(content, folder, names, recipe.output, recipe.dpi)),
                           notes="; ".join(notes))
        with OutputFolder(folder) as out:
            new = out.new(stem, ".docx" if recipe.output == "docx" else ".pdf")
            if recipe.output == "docx":
                lost = convert.to_docx(content, new, True)
                if lost["imagen"] or lost["sin_texto"] or lost["incompletas"]:
                    notes.append("alguna página puede haber quedado incompleta")
            elif recipe.output == "compress":
                convert.compress(content, new, recipe.level)
            elif recipe.output == "pdfa":
                convert.to_pdfa(content, new)
            else:
                engine.build(content, new)
            return Outcome(path, tuple(out.publish()), notes="; ".join(notes))


def run(paths: Sequence[str], recipe: Recipe, folder: str, password: str = "") -> list[Outcome]:
    """Un fichero que falla no detiene a los demás. Nunca pisa ficheros existentes."""
    result = []
    for i, path in enumerate(paths):
        with part(i, len(paths)):
            try:
                result.append(_one(path, recipe, folder, password))
            except PasswordNeeded:
                result.append(Outcome(path, error="Pide una contraseña distinta." if password else "Pide contraseña."))
            except (PdfError, OSError) as e:
                result.append(Outcome(path, error=str(e)))
            except Exception as e:  # fichero raro: se anota y se sigue
                result.append(Outcome(path, error=f"Error inesperado: {e or type(e).__name__}"))
    return result
