"""Reconocer texto, firmar, comparar, PDF/A, campos nuevos y lotes, sin ventana."""
import datetime
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace

import docx
import pikepdf
import pymupdf
import pytest
from forms import make_form
from test_content import leaks, pixels, refs, save, src

from euamopdf.core import batch, compare, convert, engine, ocr, sign
from euamopdf.core.document import Content, Document, PageRef, Source
from euamopdf.core.edits import Edit, Field, Protection
from euamopdf.core.marks import HeaderFooter, Watermark

needs_ocr = pytest.mark.skipif("spa" not in ocr.languages(), reason="hace falta Tesseract con español")
needs_gs = pytest.mark.skipif(not shutil.which("gs"), reason="hace falta Ghostscript")
LINES = ("Solicitude de prácticas en empresas", "El importe total es de 1250 euros.", "Firmado en Santiago de Compostela")
NOWHERE = (0.0,) * 4


def load(path, sid=1, **k):
    engine._cache.clear()
    return Content(refs(path, sid), {sid: src(path, sid)}, **k)


# --- reconocer texto ---------------------------------------------------------------


@pytest.fixture
def scan(tmp_path):
    """Página que solo es una imagen de 200 ppp."""
    d = pymupdf.open()
    p = d.new_page()
    for i, text in enumerate(LINES):
        p.insert_text((72, 100 + 40 * i), text, fontsize=16)
    p.get_pixmap(dpi=200).save(tmp_path / "s.png")
    d = pymupdf.open()
    p = d.new_page()
    p.insert_image(p.rect, filename=tmp_path / "s.png")
    d.save(tmp_path / "s.pdf")
    engine._cache.clear()
    return str(tmp_path / "s.pdf")


def read(path, tmp_path, rotation=0, **k):
    ref = replace(refs(path)[0], rotation=rotation)
    layers = ocr.recognise([(0, ref)], {1: src(path)}, ("spa",), str(tmp_path / "capa.pdf"), **k)
    return ref, layers


@needs_ocr
@pytest.mark.parametrize("rotation", [0, 270])
def test_ocr_layer_matches_the_picture(scan, tmp_path, rotation):
    ref, layers = read(scan, tmp_path, rotation)
    words = engine.page_info(src(scan), 0, layers[0]).words
    number = next(w for w in words if w[4] == "1250")
    start = 72 + pymupdf.get_text_length("El importe total es de ", fontsize=16)
    width = pymupdf.get_text_length("1250", fontsize=16)
    assert number[0] == pytest.approx(start, abs=2) and number[2] == pytest.approx(start + width, abs=2)
    assert number[1] < 130 and number[3] > 139  # la línea entera
    out = tmp_path / "o.pdf"
    engine.build(Content((replace(ref, edits=(layers[0],)),), {1: src(scan)}), str(out))
    text = " ".join(pymupdf.open(out)[0].get_text().split())
    assert all(x in text for x in LINES)
    same = abs(pixels(src(scan)).astype(int) - pixels(src(scan), (layers[0],))).max()
    assert same == 0  # no se ve
    assert not engine.page_info(src(str(out)), 0).lines  # el texto invisible no se ofrece para modificar


@needs_ocr
def test_redact_recognised_text(scan, tmp_path):
    ref, layers = read(scan, tmp_path)
    word = next(w for w in engine.page_info(src(scan), 0, layers[0]).words if w[4] == "1250")
    out = str(tmp_path / "o.pdf")
    engine.build(Content((replace(ref, edits=(layers[0], Edit("redact", (word[:4],)))),), {1: src(scan)}), out)
    assert not leaks(out, "1250") and "importe" in pymupdf.open(out)[0].get_text()
    engine._cache.clear()
    a = pixels(src(out), scale=2)
    x0, y0, x1, y1 = (round(2 * v) for v in word[:4])
    around = a[y0 - 2:y1 + 2, x0 - 6:x1 + 6].copy()
    around[2:-2, 6:-6] = 255
    assert (around < 128).mean() < 0.02  # no asoma ninguna letra


@needs_ocr
def test_ocr_skips_text_and_does_not_repeat_it(scan, make_pdf, tmp_path):
    typed = make_pdf("texto", 1)
    assert not read(typed, tmp_path)[1]
    _, layers = read(scan, tmp_path)
    once = str(tmp_path / "una.pdf")
    engine.build(Content((replace(refs(scan)[0], edits=(layers[0],)),), {1: src(scan)}), once)
    engine._cache.clear()
    assert not read(once, tmp_path, only_scanned=False)[1]


@needs_ocr
def test_recognised_scan_to_word(scan, tmp_path):
    ref, layers = read(scan, tmp_path)
    result = convert.to_docx(Content((replace(ref, edits=(layers[0],)),), {1: src(scan)}), str(tmp_path / "a.docx"), True)
    assert result == {"imagen": [], "sin_texto": [], "incompletas": [], "reconocidas": [1]}
    text = " ".join(p.text for p in docx.Document(tmp_path / "a.docx").paragraphs)
    assert all(x in " ".join(text.split()) for x in LINES)


def test_layers_undo_in_one_step():
    d = Document([PageRef(1, i, (10, 10)) for i in range(3)])
    d.set_layers({0: Edit("ocr", path="a"), 2: Edit("ocr", path="b")})
    d.set_layers({0: Edit("ocr", path="c")})
    assert [len(p.edits) for p in d.pages] == [1, 0, 1] and d.pages[0].edits[0].path == "c"
    d.undo()
    d.undo()
    assert not any(p.edits for p in d.pages)


# --- firma digital --------------------------------------------------------------------


def make_certificate(path, password="clavé", days=30):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Iñaki Peña")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(7)
            .not_valid_before(now - datetime.timedelta(60)).not_valid_after(now + datetime.timedelta(days))
            .sign(key, hashes.SHA256()))
    path.write_bytes(pkcs12.serialize_key_and_certificates(
        b"x", key, cert, None, serialization.BestAvailableEncryption(password.encode())))
    return str(path)


@pytest.fixture
def cert(tmp_path):
    return make_certificate(tmp_path / "c.p12")


@pytest.mark.parametrize("own", [0, 90, 270])
@pytest.mark.parametrize("lock", [None, Protection("ñu", "dueño", can_copy=False)])
def test_sign_and_verify(make_pdf, tmp_path, cert, own, lock):
    path, out = make_pdf("a", 2), str(tmp_path / "f.pdf")
    with pymupdf.open(path) as d:
        d[1].set_rotation(own)
        d.save(tmp_path / "g.pdf")
    content = load(str(tmp_path / "g.pdf"), protection=lock)
    sign.sign(content, out, sign.SignOptions(cert, "clavé", "Conforme", "Lugo", "bottom-right", 1))
    signed = Source(1, out, "f", "ñu" if lock else "")
    (s,) = sign.verify(signed)
    assert (s.signer, s.intact, s.whole, s.changes, s.trusted, s.error) == ("Iñaki Peña", True, True, False, False, "")
    engine._cache.clear()
    a = pixels_of(signed, 1)
    h, w = a.shape[:2]
    assert (a[h - 70:h - 24, w - 214:w - 24] < 200).any() and not (a[h - 70:h - 24, 24:200] < 200).any()
    if lock:
        with pikepdf.open(out, password="ñu") as p:
            assert not p.allow.extract and p.allow.print_highres


def pixels_of(source, index):
    import numpy as np
    w, h, stride, data = engine.render(source, index, 0, 1)
    return np.frombuffer(data, np.uint8).reshape(h, stride)[:, :w * 3].reshape(h, w, 3)


def test_second_signature_and_tampering(make_pdf, tmp_path, cert):
    one, two = str(tmp_path / "1.pdf"), str(tmp_path / "2.pdf")
    options = sign.SignOptions(cert, "clavé")
    sign.sign(load(make_pdf("a", 1)), one, options)
    sign.sign(load(one), two, options)
    first, second = sign.verify(src(two))
    assert first.intact and not first.whole and not first.changes and second.whole
    with pymupdf.open(one) as d:
        d[0].insert_text((72, 300), "colado")
        d.saveIncr()
    (s,) = sign.verify(src(one))
    assert s.changes
    data = open(two, "rb").read().replace(b"/MediaBox", b"/MediaBax", 1)
    open(two, "wb").write(data)
    assert not all(s.intact for s in sign.verify(src(two)))


def test_wrong_certificate(tmp_path, cert):
    for path, password in ((cert, "otra"), (str(tmp_path / "no.p12"), ""), (__file__, "")):
        with pytest.raises(engine.PdfError):
            sign.read_certificate(path, password)
    assert not sign.read_certificate(make_certificate(tmp_path / "v.p12", days=-1), "clavé").current
    assert "clavé" not in repr(sign.SignOptions(cert, "clavé"))


# --- comparar -----------------------------------------------------------------------------


def write(path, pages, draw=None):
    with pymupdf.open() as d:
        for i, text in enumerate(pages):
            p = d.new_page()
            p.insert_textbox((60, 60, 535, 780), text, fontsize=11)
            if draw == i:
                p.draw_rect((100, 600, 200, 650), fill=(0, 0, 1))
        d.save(path)
    return str(path)


def test_compare(tmp_path):
    pages = [" ".join(f"p{n}w{i}" for i in range(80)) for n in range(5)]
    changed = [pages[0], pages[1].replace("p1w5 ", "otra cosa "), pages[2], "recién llegada " * 20, pages[4]]
    a, b = write(tmp_path / "a.pdf", pages), write(tmp_path / "b.pdf", changed, draw=0)
    out = str(tmp_path / "r.pdf")
    result = compare.compare(load(a), src(b), out, ("uno", "dos"))
    assert result[0].look and (result[1].removed, result[1].added) == (1, 2) and result[2].equal and result[-1].equal
    assert {(c.a, c.b) for c in result[3:-1]} == {(3, None), (None, 3)}
    with pymupdf.open(out) as d:
        assert len(d) == 6 and "uno, página 2" in d[1].get_text() and "dos: no está" in "".join(p.get_text() for p in d)
    assert all(c.equal for c in compare.compare(load(a), src(a), out, ("a", "a")))


def test_compare_ignores_text_moved_to_next_page(tmp_path):
    words = [f"w{i}" for i in range(200)]
    a = write(tmp_path / "a.pdf", [" ".join(words[:100]), " ".join(words[100:])])
    b = write(tmp_path / "b.pdf", [" ".join(words[:90]), " ".join(words[90:])])
    assert not any(c.removed or c.added for c in compare.compare(load(a), src(b), str(tmp_path / "r.pdf"), ("a", "b")))


# --- PDF/A ----------------------------------------------------------------------------------


@needs_gs
def test_pdfa(tmp_path):
    out = str(tmp_path / "o.pdf")
    content = load(make_form(tmp_path / "f.pdf"), values=(((1, "datos.nombre"), "Ana"),), protection=Protection("x"))
    convert.to_pdfa(content, out)
    with pikepdf.open(out) as p:  # sin contraseña
        assert p.open_metadata().pdfa_status == "2B" and p.Root.OutputIntents[0].DestOutputProfile is not None
    assert "Ana" in pymupdf.open(out)[0].get_text()


# --- campos nuevos ----------------------------------------------------------------------------


@pytest.mark.parametrize("own", [0, 90, 180])
@pytest.mark.parametrize("form", [False, True])
def test_new_fields(make_pdf, tmp_path, own, form):
    base = make_form(tmp_path / "f.pdf") if form else make_pdf("a", 1)
    with pymupdf.open(base) as d:
        d[0].set_rotation(own)
        d.save(tmp_path / "g.pdf")
    new = [Edit("field", ((60, 100, 260, 122),), field=Field("nombre", "text", NOWHERE, "Ana Peña", max_length=20)),
           Edit("field", ((60, 140, 260, 200),), field=Field("notas", "text", NOWHERE, "a", multiline=True)),
           Edit("field", ((60, 220, 76, 236),), field=Field("ok", "check", NOWHERE, "Yes")),
           Edit("field", ((60, 250, 200, 270),), field=Field("grado", "combo", NOWHERE, "B", choices=(("A", "A"), ("B", "B"))))]
    out = str(tmp_path / "o.pdf")
    save(str(tmp_path / "g.pdf"), out, *new)
    engine._cache.clear()
    fields = {f.name: f for f in engine.page_info(src(out), 0).fields}
    for e in new:
        f = fields[e.field.name]
        assert (f.kind, f.value, f.multiline, f.max_length) == (e.field.kind, e.field.value, e.field.multiline, e.field.max_length)
        assert f.rect == pytest.approx(e.rects[0], abs=1)
    if form:
        assert "datos.nombre" in fields
    filled = str(tmp_path / "p.pdf")
    save(out, filled, values=(((1, "nombre"), "Eva"), ((1, "ok"), "Off")))
    engine._cache.clear()
    values = {f.name: f.value for f in engine.page_info(src(filled), 0).fields}
    assert values["nombre"] == "Eva" and values["ok"] == "Off"
    with pikepdf.open(filled) as p:
        names = [str(f.get("/T", "")) for f in p.Root.AcroForm.Fields]
        assert names.count("nombre") == 1 and {"notas", "ok", "grado"} <= set(names)


def test_duplicated_page_gets_other_field_names(make_pdf, tmp_path):
    page = replace(refs(make_pdf("a", 1))[0], edits=(Edit("field", ((60, 100, 260, 122),), field=Field("n", "text", NOWHERE, "")),))
    out = str(tmp_path / "o.pdf")
    engine.build(Content((page, page), {1: src(str(tmp_path / "a.pdf"))}), out)
    with pymupdf.open(out) as d:
        assert [w.field_name for p in d for w in p.widgets()] == ["n", "n 2"]


# --- lotes ------------------------------------------------------------------------------------


def test_recipe_round_trip_and_bad_ones():
    r = batch.Recipe("compress", ("spa",), HeaderFooter(start=3), Watermark("ñ"), True, True, "baja", 200)
    assert batch.load(batch.dump(r)) == r and batch.load(batch.dump(batch.Recipe())) == batch.Recipe()
    good = json.loads(batch.dump(r))
    for change in ({"output": "exe"}, {"dpi": 9e9}, {"ocr": ["../x"]}, {"nuevo": 1}, {"header": {"texts": ["a"]}},
                   {"watermark": {"text": "a", "color": "rojo"}}, {"level": None}, {"clean": "sí"}):
        with pytest.raises(engine.PdfError):
            batch.load(json.dumps({**good, **change}))
    for text in ("", "[]", "3", "{"):
        with pytest.raises(engine.PdfError):
            batch.load(text)


def test_batch_keeps_going_and_never_overwrites(make_pdf, tmp_path):
    out = tmp_path / "salida"
    out.mkdir()
    (out / "a.pdf").write_text("mío")
    a, locked = make_pdf("a", 2), make_pdf("cerrado", 1, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x")
    (tmp_path / "roto.pdf").write_text("no")
    recipe = batch.Recipe(header=HeaderFooter(("", "", "", "", "pie {n}", "")), watermark=Watermark("COPIA"), clean=True)
    ok, bad, broken, gone = batch.run([a, locked, str(tmp_path / "roto.pdf"), str(tmp_path / "no.pdf")], recipe, str(out))
    assert (out / "a.pdf").read_text() == "mío" and ok.files == (str(out / "a (2).pdf"),)
    assert "contraseña" in bad.error and broken.error and gone.error
    text = pymupdf.open(ok.files[0])[1].get_text()
    assert "pie 2" in text and "COPIA" in text and "a-pag2" in text
    (one,) = batch.run([locked], batch.Recipe(), str(out), "x")
    assert not one.error and "protegido" in one.notes
    assert sorted(os.listdir(out)) == ["a (2).pdf", "a.pdf", "cerrado.pdf"]


@pytest.mark.parametrize("output,names", [("compress", ["a.pdf"]), ("docx", ["a.docx"]), ("png", ["a 1.png", "a 2.png"]),
                                          pytest.param("pdfa", ["a.pdf"], marks=needs_gs)])
def test_batch_outputs(make_pdf, tmp_path, output, names):
    out = tmp_path / "salida"
    out.mkdir()
    (one,) = batch.run([make_pdf("a", 2)], batch.Recipe(output, flatten=True), str(out))
    assert not one.error and sorted(os.listdir(out)) == names


def test_batch_from_command_line(make_pdf, tmp_path):
    (tmp_path / "r.json").write_text(batch.dump(batch.Recipe()))
    out = tmp_path / "salida"
    out.mkdir()
    done = subprocess.run([sys.executable, "-m", "euamopdf", "--lote", str(tmp_path / "r.json"), "--salida", str(out),
                           make_pdf("a", 1), str(tmp_path / "no.pdf")], capture_output=True, text=True)
    assert done.returncode == 1 and "no.pdf" in done.stderr and os.listdir(out) == ["a.pdf"]
