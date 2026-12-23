"""Comprobación de una instalación: ejecuta cada función con un documento inventado."""
from __future__ import annotations

import datetime
import os
import shutil
import tempfile
from dataclasses import replace

import pymupdf

from . import compare, convert, engine, ocr, search, sign
from .document import Content, PageRef, Source
from .edits import Edit
from .marks import HeaderFooter, Marks, resolve_all

TEXT = "Documento de prueba con un dato privado"


def _certificate(path: str) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Prueba")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(1)).not_valid_after(now + datetime.timedelta(1)).sign(key, hashes.SHA256()))
    with open(path, "wb") as f:
        f.write(pkcs12.serialize_key_and_certificates(b"p", key, cert, None, serialization.BestAvailableEncryption(b"x")))


def run() -> bool:
    """Escribe el resultado de cada comprobación. True si no falla ninguna."""
    good = True
    with tempfile.TemporaryDirectory(prefix="euamopdf-prueba") as work:
        def at(name: str) -> str:
            return os.path.join(work, name)

        def load(path: str) -> Content:
            pages = tuple(PageRef(1, i, s) for i, s in enumerate(engine.inspect(path).sizes))
            return Content(pages, {1: Source(1, path, "prueba")})

        def text(path: str) -> str:
            with pymupdf.open(path) as d:
                return " ".join(" ".join(p.get_text() for p in d).split())
        with pymupdf.open() as d:
            d.new_page().insert_text((72, 100), TEXT, fontsize=16)
            d.save(at("a.pdf"))
            d[0].get_pixmap(dpi=200).save(at("a.png"))
        doc = load(at("a.pdf"))

        def redact() -> bool:
            found = search.search(doc.pages, doc.sources, {}, "PRIVADO")
            page = replace(doc.pages[0], edits=(Edit("redact", found[0][1]),))
            engine.build(replace(doc, pages=(page,), marks=tuple(resolve_all(Marks(HeaderFooter()), 1))), at("b.pdf"))
            return "privado" not in text(at("b.pdf")) and "prueba" in text(at("b.pdf"))

        def signature() -> bool:
            _certificate(at("c.p12"))
            sign.sign(doc, at("f.pdf"), sign.SignOptions(at("c.p12"), "x", corner="bottom-left"))
            (s,) = sign.verify(Source(1, at("f.pdf"), "f"))
            return s.intact and s.whole

        def recognise() -> bool:
            convert.image_to_pdf(at("a.png"), at("s.pdf"))
            scan = load(at("s.pdf"))
            return bool(ocr.recognise(list(enumerate(scan.pages)), scan.sources, ocr.languages()[:1], at("capa.pdf")))

        def office() -> bool:
            with open(at("o.rtf"), "w") as f:
                f.write("{\\rtf1 " + TEXT + "}")
            return convert.office_to_pdf(at("o.rtf"), at("o.pdf")) and TEXT in text(at("o.pdf"))
        os.mkdir(at("img"))
        for name, needed, check in (
                ("Buscar, censurar y numerar", True, redact),
                ("Exportar a Word", True, lambda: not convert.to_docx(doc, at("a.docx"), True)["incompletas"]),
                ("Exportar a imágenes", True, lambda: len(convert.to_images(doc, at("img"), ["x"], "png", 72)) == 1),
                ("Comprimir", True, lambda: bool(convert.compress(doc, at("z.pdf"), "baja"))),
                ("Comparar", True, lambda: compare.compare(doc, doc.sources[1], at("i.pdf"), ("a", "b"))[0].equal),
                ("Firmar y comprobar firmas", True, signature),
                ("PDF/A (Ghostscript)", shutil.which("gs"), lambda: convert.to_pdfa(doc, at("p.pdf"))),
                ("Reconocer texto (Tesseract)", ocr.languages(), recognise),
                ("Documentos de oficina (LibreOffice)", shutil.which("soffice") or shutil.which("libreoffice"), office)):
            if not needed:
                print(f"-  {name}: no está instalado")
                continue
            try:
                ok, why = check(), ""
            except Exception as e:
                ok, why = False, f": {e or type(e).__name__}"
            good &= bool(ok)
            print(f"{'✓' if ok else '✗'}  {name}{why}")
    return good
