import os
import shutil

import docx
import pymupdf
import pytest
from PIL import Image

from euamopdf.core import convert, engine
from euamopdf.core.document import Source, PageRef


def load(path):
    return [PageRef(1, i, s) for i, s in enumerate(engine.inspect(path).sizes)], {1: Source(1, path, "x.pdf")}


@pytest.mark.parametrize("orientation,size,corner", [
    (1, (842, 421), (0.1, 0.1)), (3, (842, 421), (0.9, 0.9)), (6, (421, 842), (0.9, 0.1)), (8, (421, 842), (0.1, 0.9))])
def test_jpeg_orientation(tmp_path, orientation, size, corner):
    im = Image.new("RGB", (400, 200), "white")
    im.paste("red", (0, 0, 80, 40))
    exif = Image.Exif()
    exif[0x0112] = orientation
    src, out = str(tmp_path / "a.jpg"), str(tmp_path / "a.pdf")
    im.save(src, exif=exif, quality=95)
    convert.image_to_pdf(src, out)
    with pymupdf.open(out) as d:
        assert (round(d[0].rect.width), round(d[0].rect.height)) == size
        pix = d[0].get_pixmap()
        r, g, b = pix.pixel(int(pix.width * corner[0]), int(pix.height * corner[1]))
        assert r > 200 and g < 60


def test_jpeg_not_recompressed(tmp_path):
    src, out = str(tmp_path / "a.jpg"), str(tmp_path / "a.pdf")
    Image.effect_noise((300, 300), 60).convert("RGB").save(src, quality=90)
    convert.image_to_pdf(src, out)
    with pymupdf.open(out) as d:
        raw = d.xref_stream_raw(d[0].get_images()[0][0])
    assert len(raw) == os.path.getsize(src)


@pytest.mark.parametrize("ext,mode", [("png", "RGBA"), ("png", "P"), ("webp", "RGB"), ("bmp", "RGB"), ("gif", "P"), ("png", "I;16")])
def test_image_formats(tmp_path, ext, mode):
    src, out = str(tmp_path / f"a.{ext}"), str(tmp_path / "a.pdf")
    Image.new(mode, (50, 80)).save(src)
    convert.image_to_pdf(src, out)
    assert len(engine.inspect(out).sizes) == 1


def test_multipage_tiff_and_bad_image(tmp_path):
    src, out = str(tmp_path / "a.tif"), str(tmp_path / "a.pdf")
    Image.new("L", (50, 80)).save(src, save_all=True, append_images=[Image.new("L", (80, 50))])
    convert.image_to_pdf(src, out)
    assert len(engine.inspect(out).sizes) == 2
    (tmp_path / "b.png").write_bytes(b"no")
    with pytest.raises(engine.PdfError):
        convert.image_to_pdf(str(tmp_path / "b.png"), out)


def test_to_images(make_pdf, tmp_path):
    refs, srcs = load(make_pdf("a", 2))
    for fmt, magic in (("png", b"\x89PNG"), ("jpg", b"\xff\xd8")):
        files = convert.to_images(refs, srcs, str(tmp_path), [(), ()], ["a 1", "a 2"], fmt, 100)
        assert [os.path.basename(f) for f in files] == [f"a 1.{fmt}", f"a 2.{fmt}"]
        assert open(files[0], "rb").read(4).startswith(magic)
        assert Image.open(files[0]).size == (827, 1170)
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".euamopdf")]


def test_compress(tmp_path, make_pdf):
    src = str(tmp_path / "a.jpg")
    Image.effect_noise((2500, 3500), 40).convert("RGB").save(src, quality=95)
    pdf, out = str(tmp_path / "a.pdf"), str(tmp_path / "out.pdf")
    convert.image_to_pdf(src, pdf)
    refs, srcs = load(pdf)
    before, after = convert.compress(refs, srcs, out, [()], "media")
    assert after < before / 3 and os.path.getsize(out) == after
    refs, srcs = load(out)
    before, after = convert.compress(refs, srcs, str(tmp_path / "otra.pdf"), [()], "alta")
    assert after <= before


@pytest.fixture(scope="module")
def report_pdf(tmp_path_factory):
    if not shutil.which("soffice"):
        pytest.skip("sin LibreOffice")
    folder = tmp_path_factory.mktemp("office")
    d = docx.Document()
    d.add_heading("Informe anual", 0)
    d.add_heading("Introducción", 1)
    d.add_paragraph("Texto corrido suficientemente largo para ocupar varias líneas del documento. " * 6)
    for t in ("Primer punto", "Segundo punto"):
        d.add_paragraph(t, style="List Bullet")
    d.add_paragraph("Párrafo intermedio.")
    table = d.add_table(rows=2, cols=2, style="Table Grid")
    for i, c in enumerate(c for r in table.rows for c in r.cells):
        c.text = f"celda{i}"
    d.save(folder / "informe.docx")
    out = str(folder / "informe.pdf")
    convert.office_to_pdf(str(folder / "informe.docx"), out)
    return out


def test_docx_keeps_structure(report_pdf, tmp_path):
    refs, srcs = load(report_pdf)
    out = str(tmp_path / "o.docx")
    assert convert.to_docx(refs, srcs, out, [()] * len(refs), True) == {"imagen": [], "sin_texto": [], "incompletas": []}
    d = docx.Document(out)
    style = {p.text.strip(): p.style.name for p in d.paragraphs if p.text.strip()}
    assert style["Informe anual"] == "Heading 1" and style["Introducción"].startswith("Heading")
    assert style["Primer punto"] == style["Segundo punto"] == "List Bullet"
    assert len(d.tables) == 1 and d.tables[0].cell(1, 1).text.strip() == "celda3"
    assert any(t.startswith("Texto corrido") and s == "Normal" for t, s in style.items())


def test_docx_failed_page_becomes_picture(make_pdf, tmp_path, monkeypatch):
    from pdf2docx.page.Page import Page
    original = Page.parse
    monkeypatch.setattr(Page, "parse", lambda self, **k: 1 / 0 if self.id == 1 else original(self, **k))
    refs, srcs = load(make_pdf("a", 3))
    out = str(tmp_path / "o.docx")
    assert convert.to_docx(refs, srcs, out, [()] * 3, True)["imagen"] == [2]
    assert len(docx.Document(out).inline_shapes) == 1


def test_docx_identical_keeps_page_count(make_pdf, tmp_path):
    if not shutil.which("soffice"):
        pytest.skip("sin LibreOffice")
    refs, srcs = load(make_pdf("a", 3))
    out, back = str(tmp_path / "o.docx"), str(tmp_path / "o.pdf")
    convert.to_docx(refs, srcs, out, [()] * 3, False)
    convert.office_to_pdf(out, back)
    assert len(engine.inspect(back).sizes) == 3


def test_office_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(convert.shutil, "which", lambda _: None)
    with pytest.raises(engine.PdfError, match="LibreOffice"):
        convert.office_to_pdf("x.docx", "y.pdf")


def test_docx_includes_annotations_and_fields(make_pdf, tmp_path):
    path = make_pdf("a", 1)
    with pymupdf.open(path) as d:
        d[0].add_freetext_annot(pymupdf.Rect(72, 200, 300, 220), "Anotado aparte")
        w = pymupdf.Widget()
        w.field_name, w.field_type, w.rect, w.field_value = "n", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(72, 300, 300, 320), "Rellenado"
        d[0].add_widget(w)
        d.save(path + "x")
    refs, srcs = load(path + "x")
    out = str(tmp_path / "o.docx")
    assert convert.to_docx(refs, srcs, out, [()], True)["incompletas"] == []
    text = "\n".join("".join(e.itertext()) for e in [docx.Document(out).element.body])
    assert "Anotado aparte" in text and "Rellenado" in text


def test_compress_keeps_transparency_and_small_jpegs(tmp_path):
    im = Image.effect_noise((1200, 1200), 40).convert("RGBA")
    im.putalpha(Image.linear_gradient("L").resize((1200, 1200)))
    im.save(tmp_path / "a.png")
    Image.effect_noise((300, 300), 40).convert("RGB").save(tmp_path / "b.jpg", quality=20)
    d = pymupdf.open()
    p = d.new_page()
    p.draw_rect((0, 0, 595, 400), fill=(0, 0.5, 0))
    p.insert_image((50, 50, 250, 250), filename=str(tmp_path / "a.png"))
    p.insert_image((300, 50, 550, 300), filename=str(tmp_path / "b.jpg"))
    d.save(tmp_path / "a.pdf")
    refs, srcs = load(str(tmp_path / "a.pdf"))
    out = str(tmp_path / "o.pdf")
    before, after = convert.compress(refs, srcs, out, [()], "baja")
    assert after < before / 2
    with pymupdf.open(out) as o:
        a, b = d[0].get_pixmap(dpi=36), o[0].get_pixmap(dpi=36)
        assert max(abs(x - y) for x, y in zip(a.samples, b.samples)) < 60
        jpg = [o.xref_stream_raw(i[0]) for i in o[0].get_images() if i[2] == 300]
    assert jpg == [(tmp_path / "b.jpg").read_bytes()]
