"""Firma digital con certificado (.p12/.pfx) y comprobación de firmas. Nunca usa la red:
ni sellos de tiempo ni consultas de revocación."""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
import warnings
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

import pymupdf

from . import engine
from .document import Content, Source
from .edits import Protection
from .engine import PdfError, atomic_output, check_output, compose

logging.getLogger("pyhanko").setLevel(logging.CRITICAL)
logging.getLogger("pyhanko_certvalidator").setLevel(logging.CRITICAL)

CORNERS = ("bottom-left", "bottom-right", "top-left", "top-right")
_AUTHORITIES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")
STAMP = (190.0, 46.0)


@dataclass(frozen=True)
class Certificate:
    subject: str
    issuer: str
    until: datetime
    since: datetime

    @property
    def current(self) -> bool:
        return self.since <= datetime.now(timezone.utc) <= self.until


@dataclass(frozen=True)
class SignOptions:
    path: str
    password: str = field(default="", repr=False)
    reason: str = ""
    location: str = ""
    corner: str = ""  # uno de CORNERS; vacío: firma sin dibujo
    row: int = 0  # página del dibujo


@dataclass(frozen=True)
class Signature:
    signer: str
    issuer: str
    when: datetime | None
    intact: bool  # lo firmado no se ha tocado
    whole: bool  # cubre el fichero entero
    changes: bool  # cambios posteriores que no son los permitidos (rellenar, firmar)
    trusted: bool  # emitida por una autoridad que el sistema reconoce
    error: str = ""


def _name(name) -> str:
    parts = name.native
    value = parts.get("common_name") or parts.get("organization_name") or name.human_friendly
    return value if isinstance(value, str) else ", ".join(value)


def _signer(path: str, password: str):
    warnings.simplefilter("ignore")
    from pyhanko.sign import signers

    try:
        with open(path, "rb") as f:
            f.read(1)
    except OSError as e:
        raise PdfError(f"No se puede leer el certificado: {e.strerror}.") from e
    signer = signers.SimpleSigner.load_pkcs12(path, passphrase=password.encode() or None)
    if signer is None or signer.signing_cert is None:
        raise PdfError("No se puede abrir el certificado: la contraseña no es correcta o el fichero no es un .p12 válido.")
    return signer


def read_certificate(path: str, password: str) -> Certificate:
    cert = _signer(path, password).signing_cert
    return Certificate(_name(cert.subject), _name(cert.issuer), cert.not_valid_after, cert.not_valid_before)


def _stamp(folder: str, name: str, options: SignOptions, turn: int) -> str:
    """Dibujo de la firma, ya girado para que se vea derecho en la página."""
    w, h = STAMP
    lines = [("Firmado digitalmente por", 7), (name, 9), (datetime.now().astimezone().strftime("%d/%m/%Y %H:%M:%S %z"), 7)]
    if options.reason:
        lines.append((options.reason, 7))
    path = os.path.join(folder, "sello.pdf")
    with pymupdf.open() as flat, pymupdf.open() as out:
        page = flat.new_page(width=w, height=h)
        page.draw_rect(page.rect + (0.5, 0.5, -0.5, -0.5), color=(0.2, 0.3, 0.6), fill=(1, 1, 1), width=0.7)
        y = 3.0
        for text, size in lines:
            font = engine._font(text)
            size = min(size, size * (w - 10) / max(font.text_length(text, size), 1))
            y += size * 1.25
            writer = pymupdf.TextWriter(page.rect)
            writer.append((5, y), text, font=font, fontsize=size)
            writer.write_text(page, color=(0.1, 0.1, 0.3))
        flat.subset_fonts()
        sheet = out.new_page(width=h if turn % 180 else w, height=w if turn % 180 else h)
        sheet.show_pdf_page(sheet.rect, flat, 0, rotate=turn, keep_proportion=False)
        out.save(path)
    return path


def _place(pdf: str, password: str, options: SignOptions) -> tuple[tuple[float, ...], int]:
    """Caja en coordenadas PDF de la página sin girar, y su giro."""
    with engine._open(pdf, password) as doc:
        page = doc[options.row]
        w, h = page.rect.br
        margin = 24
        edge, side = options.corner.split("-")
        x = margin if side == "left" else w - margin - STAMP[0]
        y = margin if edge == "top" else h - margin - STAMP[1]
        turn = page.rotation
        seen = pymupdf.Rect(x, y, x + STAMP[0], y + STAMP[1])
        box = (seen * page.derotation_matrix).normalize()
        box = (box * ~page.transformation_matrix).normalize()
        return tuple(box), turn


def _encrypt(path: str, lock: Protection) -> None:
    """Con pikepdf: pyHanko no puede ampliar los ficheros que cifra PyMuPDF."""
    import pikepdf

    allow = pikepdf.Permissions(
        accessibility=True, extract=lock.can_copy, print_lowres=lock.can_print, print_highres=lock.can_print,
        modify_assembly=lock.can_modify, modify_annotation=lock.can_modify, modify_form=lock.can_modify,
        modify_other=lock.can_modify) if lock.owner else pikepdf.Permissions()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.save(path, encryption=pikepdf.Encryption(user=lock.user, owner=lock.owner or lock.user, R=6, allow=allow))


def sign(content: Content, target: str, options: SignOptions) -> bool:
    warnings.simplefilter("ignore")
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers
    from pyhanko.stamp import StaticStampStyle

    signer = _signer(options.path, options.password)
    lock = content.protection
    password = (lock.owner or lock.user) if lock else ""
    with atomic_output(target) as tmp, tempfile.TemporaryDirectory() as work:
        plain = os.path.join(work, "a.pdf")
        compose(replace(content, protection=None), plain)
        if lock:
            _encrypt(plain, lock)
        with open(plain, "rb") as f, open(tmp, "wb") as out:
            writer = IncrementalPdfFileWriter(f, strict=False)
            if lock:
                writer.encrypt(password)
            used = {n for n, _, _ in fields.enumerate_sig_fields(writer.prev)}
            name = next(f"Firma{i}" for i in range(1, 1000) if f"Firma{i}" not in used)
            style, spec = None, fields.SigFieldSpec(name)
            if options.corner:
                box, turn = _place(plain, password, options)
                spec = fields.SigFieldSpec(name, on_page=options.row, box=box)
                art = _stamp(work, _name(signer.signing_cert.subject), options, turn)
                style = StaticStampStyle.from_pdf_file(art, border_width=0, background_opacity=1)
            meta = signers.PdfSignatureMetadata(
                field_name=name, md_algorithm="sha256", reason=options.reason or None, location=options.location or None,
                subfilter=fields.SigSeedSubFilter.PADES)
            signers.PdfSigner(meta, signer, stamp_style=style, new_field_spec=spec).sign_pdf(writer, output=out)
        check_output(tmp, len(content.pages), lock)
    return True


def _roots() -> list:
    from asn1crypto import pem, x509

    for path in _AUTHORITIES:
        if os.path.exists(path):
            with open(path, "rb") as f:
                return [x509.Certificate.load(der) for _, _, der in pem.unarmor(f.read(), multiple=True)]
    return []


def verify(source: Source) -> list[Signature]:
    warnings.simplefilter("ignore")
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.diff_analysis import ModificationLevel
    from pyhanko.sign.validation import KeyUsageConstraints, SignatureCoverageLevel, validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    result = []
    with open(source.path, "rb") as f:
        try:
            reader = PdfFileReader(f, strict=False)
            if reader.encrypted:
                reader.decrypt(source.password)
            found = list(reader.embedded_regular_signatures)
        except Exception as e:
            raise PdfError("No se pueden leer las firmas de este PDF.") from e
        roots = _roots()
        usage = KeyUsageConstraints(key_usage={"non_repudiation", "digital_signature"}, match_all_key_usages=False)
        for one in found:
            cert = one.signer_cert
            who, issuer = _name(cert.subject), _name(cert.issuer)
            try:
                context = ValidationContext(trust_roots=roots, allow_fetching=False, revocation_mode="soft-fail")
                status = validate_pdf_signature(one, signer_validation_context=context, key_usage_settings=usage)
                whole = status.coverage == SignatureCoverageLevel.ENTIRE_FILE
                # Sin poder interpretar lo añadido después, se da por cambiado.
                level = status.modification_level
                result.append(Signature(who, issuer, status.signer_reported_dt, status.intact and status.valid, whole,
                                        not whole and level not in (ModificationLevel.NONE, ModificationLevel.LTA_UPDATES,
                                                                    ModificationLevel.FORM_FILLING), bool(status.trusted)))
            except Exception as e:
                result.append(Signature(who, issuer, None, False, False, False, False, str(e) or type(e).__name__))
    return result
