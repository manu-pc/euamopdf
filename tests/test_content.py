"""Edición del contenido original, censura, enlaces y marcadores."""

import zipfile

import numpy as np
import pikepdf
import pymupdf
import pytest
from forms import make_form
from PIL import Image

from euamopdf.core import convert, engine
from euamopdf.core.document import Content, PageRef, Source
from euamopdf.core.edits import Bookmark, Edit

SECRET = "Secreto77"


def src(path, sid=1):
    return Source(sid, str(path), "x.pdf")


def refs(path, sid=1, **k):
    return tuple(PageRef(sid, i, s, **k) for i, s in enumerate(engine.inspect(str(path)).sizes))


def save(path, out, *edits, **more):
    pages = refs(path)
    pages = (PageRef(1, 0, pages[0].size, more.pop("rotation", 0), tuple(edits)), *pages[1:])
    engine.build(Content(pages, {1: src(path)}, **more), str(out))
    with pikepdf.open(out) as p:
        assert not p.check_pdf_syntax()
    return pymupdf.open(out)


def pixels(source, edits=(), scale=1):
    engine._cache.clear()  # en las pruebas se reescribe el mismo fichero
    w, h, stride, data = engine.render(source, 0, 0, scale, tuple(edits))
    return np.frombuffer(data, np.uint8).reshape(h, stride)[:, :w * 3].reshape(h, w, 3).astype(int)


def line(path, text):
    return next(x for x in engine.page_info(src(path), 0).lines if text in x.text)


def retext(path, old, new):
    found = line(path, old)
    return Edit("retext", (found.rect,), text=found.text.replace(old, new), old=found.text)


@pytest.fixture
def two_styles(tmp_path):
    """Líneas juntas, con negrita en medio y fuentes incrustadas reducidas."""
    d = pymupdf.open()
    p = d.new_page()
    normal, bold = pymupdf.Font("tiro"), pymupdf.Font("hebo")
    w = pymupdf.TextWriter(p.rect)
    w.append((72, 100), "Importe total: ", font=normal, fontsize=12)
    w.append(w.last_point, "1250 euros", font=bold, fontsize=12)
    w.append(w.last_point, " al mes, IVA incluido", font=normal, fontsize=12)
    w.append((72, 111), "Segunda línea muy pegada", font=normal, fontsize=12)
    w.append((72, 89), "Línea anterior pegada", font=normal, fontsize=12)
    w.write_text(p)
    d.subset_fonts()
    d.save(tmp_path / "t.pdf")
    return tmp_path / "t.pdf"


@pytest.mark.parametrize("own", [0, 90, 180, 270])
def test_change_text_keeps_the_rest(two_styles, tmp_path, own):
    with pymupdf.open(two_styles) as d:
        d[0].set_rotation(own)
        d.save(tmp_path / "r.pdf")
    path = tmp_path / "r.pdf"
    if own:  # girada, la línea ya no se ve horizontal y no se ofrece
        assert not engine.page_info(src(path), 0).lines
        return
    edit = retext(path, "1250", "2015")
    assert engine.substitutes(src(path), 0, edit) == []
    before = pixels(src(path))
    d = save(path, tmp_path / "o.pdf", edit)
    text = d[0].get_text()
    words = [w[4] for w in sorted(d[0].get_text("words")) if 90 < (w[1] + w[3]) / 2 < 101]
    assert " ".join(words) == "Importe total: 2015 euros al mes, IVA incluido" and "1250" not in text
    assert "Segunda línea muy pegada" in text and "Línea anterior pegada" in text
    fonts = {s["text"].strip(): s["font"] for b in d[0].get_text("dict")["blocks"] for x in b["lines"] for s in x["spans"]}
    assert "Bold" in next(f for t, f in fonts.items() if "2015" in t)
    after = pixels(src(tmp_path / "o.pdf"))
    changed = np.argwhere(abs(before - after).max(2) > 60)
    assert changed[:, 0].min() >= 88 and changed[:, 0].max() <= 104 and changed[:, 1].min() >= 140


def test_text_seen_upright_on_rotated_page(tmp_path):
    d = pymupdf.open()
    p = d.new_page(width=400, height=600)
    p.insert_text((100, 300), "Apaisada uno", rotate=90, fontsize=14)
    p.set_rotation(90)
    d.save(tmp_path / "a.pdf")
    path = tmp_path / "a.pdf"
    out = save(path, tmp_path / "o.pdf", retext(path, "uno", "dos y tres"))
    assert "Apaisada dos y tres" in out[0].get_text() and "uno" not in out[0].get_text()
    (found,) = engine.page_info(src(tmp_path / "o.pdf"), 0).lines
    assert found.rect[0] == pytest.approx(line(path, "uno").rect[0], abs=1)


def test_missing_letters_and_deleted_line(two_styles, tmp_path):
    edit = retext(two_styles, "1250", "9876")
    assert engine.substitutes(src(two_styles), 0, edit)
    d = save(two_styles, tmp_path / "o.pdf", edit, retext(two_styles, "Segunda línea muy pegada", ""))
    assert "9876 euros al mes" in d[0].get_text() and "Segunda" not in d[0].get_text()


# --- imágenes ---------------------------------------------------------------------


@pytest.fixture
def pictures(tmp_path):
    for name, color in (("fondo", "#ddeeff"), ("rojo", "red"), ("verde", "#00a000")):
        im = Image.new("RGB", (80, 40), color)
        im.paste("black", (0, 0, 10, 10))  # esquina marcada: descubre giros y espejos
        im.save(tmp_path / f"{name}.png")
    d = pymupdf.open()
    p = d.new_page(width=400, height=300)
    p.insert_image(p.rect, filename=tmp_path / "fondo.png", keep_proportion=False)
    p.insert_image((50, 50, 130, 90), filename=tmp_path / "rojo.png")
    p.insert_image((250, 50, 330, 90), filename=tmp_path / "rojo.png")
    p.insert_text((60, 200), "Texto encima", fontsize=20)
    q = d.new_page(width=400, height=300)
    q.insert_image((50, 50, 130, 90), filename=tmp_path / "rojo.png")
    d.save(tmp_path / "i.pdf", garbage=3)
    return tmp_path


def image_edit(folder, x, rects, **k):
    box = next(b for b in engine.page_info(src(folder / "i.pdf"), 0).images if abs(b[0] - x) < 1)
    return Edit("reimage", rects, origin=box, **k)


def is_red(p):
    return p[0] > 200 and p[1] < 60


def test_move_resize_delete_replace(pictures):
    path, out = pictures / "i.pdf", pictures / "o.pdf"
    save(path, out, image_edit(pictures, 50, ((50, 120, 210, 200),)))
    a = pixels(src(out))
    assert not is_red(a[70, 100]) and is_red(a[160, 150]) and is_red(a[70, 300])
    assert sum(a[125, 55]) < 60 and is_red(a[195, 205])  # sin girar ni reflejar
    with pymupdf.open(out) as d:  # la misma imagen en la otra página no cambia
        assert is_red(d[1].get_pixmap().pixel(100, 70))
    save(path, out, image_edit(pictures, 250, ()))
    a = pixels(src(out))
    assert is_red(a[70, 100]) and not is_red(a[70, 300])
    save(path, out, image_edit(pictures, 50, ((50, 50, 130, 90),), path=str(pictures / "verde.png")))
    a = pixels(src(out))
    assert tuple(a[70, 100]) == (0, 160, 0) and is_red(a[70, 300])


def test_background_stays_behind(pictures):
    path, out = pictures / "i.pdf", pictures / "o.pdf"
    d = save(path, out, image_edit(pictures, 0, ((0, 0, 380, 280),)))
    a = pixels(src(out))
    assert is_red(a[70, 100]) and a[185:200, 60:180].min() < 60 and tuple(a[290, 390]) == (255, 255, 255)
    assert "Texto encima" in d[0].get_text()


def test_save_original_image(pictures):
    target = pictures / "extraida.png"
    box = next(b for b in engine.page_info(src(pictures / "i.pdf"), 0).images if abs(b[0] - 50) < 1)
    engine.save_image(src(pictures / "i.pdf"), 0, box, str(target))
    assert Image.open(target).size == (80, 40)


# --- censura -------------------------------------------------------------------------


def everything(path):
    """Todo lo que se puede leer del fichero: objetos y flujos descomprimidos, en varias codificaciones."""
    blob = open(path, "rb").read()
    with pikepdf.open(path) as p:
        for o in p.objects:
            blob += o.unparse(resolved=False) if not isinstance(o, pikepdf.Stream) else \
                pikepdf.Dictionary(dict(o.items())).unparse()
            if isinstance(o, pikepdf.Stream):
                try:
                    blob += o.read_bytes()
                except pikepdf.PdfError:
                    blob += o.read_raw_bytes()
    return blob


def leaks(path, text=SECRET):
    blob = everything(path).lower()
    forms = [text.encode(), text.encode("utf-16-be"), text.encode().hex().encode(), text.encode("utf-16-be").hex().encode()]
    return any(f.lower() in blob for f in forms)


@pytest.fixture
def confidential(tmp_path):
    """El secreto está en todos los sitios de la página donde puede esconderse."""
    path = tmp_path / "c.pdf"
    d = pymupdf.open(make_form(tmp_path / "f.pdf"))
    p = d[0]
    p.insert_text((60, 420), f"Publico {SECRET} visible", fontsize=12)
    p.insert_text((60, 434), "Linea de debajo", fontsize=12)
    p.add_text_annot((110, 410), f"nota {SECRET}")
    p.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(105, 408, 160, 424), "uri": f"https://x.es/{SECRET}"})
    x = p.get_contents()[-1]
    d.update_stream(x, f"/Span <</ActualText ({SECRET})>> BDC ".encode() + d.xref_stream(x) + b" EMC")
    tree = d.get_new_xref()
    d.update_object(tree, f"<</Type/StructTreeRoot/K<</S/P/ActualText({SECRET})>>>>")
    d.xref_set_key(d.pdf_catalog(), "StructTreeRoot", f"{tree} 0 R")
    d.xref_set_key(p.xref, "PieceInfo", f"<</App<</Private({SECRET})>>>>")
    d.save(path)
    assert leaks(path)
    return path


@pytest.mark.parametrize("own", [0, 90])
def test_redaction_leaves_nothing(confidential, tmp_path, own):
    with pymupdf.open(confidential) as d:
        d[0].set_rotation(own)
        d.save(tmp_path / "r.pdf")
    path, out = tmp_path / "r.pdf", tmp_path / "o.pdf"
    word = next(w for w in engine.page_info(src(path), 0).words if w[4] == SECRET)
    field = next(f for f in engine.page_info(src(path), 0).fields if f.name == "datos.nombre")
    typed = Edit("text", (word[:4],), text=SECRET, size=10)  # escrito en la app, debajo de la censura
    d = save(path, out, typed, Edit("redact", (word[:4], field.rect)), values=(((1, "datos.nombre"), SECRET),))
    assert not leaks(out)
    text = d[0].get_text()
    assert "Publico" in text and "visible" in text and "Linea de debajo" in text
    names = {w.field_name for w in d[0].widgets()}
    assert "datos.nombre" not in names and "datos.notas" in names
    a = pixels(src(out))
    x, y = int((word[0] + word[2]) / 2), int((word[1] + word[3]) / 2)
    assert a[y, x].sum() == 0
    for export in (convert.flatten, lambda c, t: convert.compress(c, t, "media")):
        page = PageRef(1, 0, refs(path)[0].size, edits=(typed, Edit("redact", (word[:4], field.rect))))
        export(Content((page,), {1: src(path)}, values=(((1, "datos.nombre"), SECRET),)), str(out))
        assert not leaks(out)


def test_redact_image_and_curves(tmp_path):
    im = Image.effect_noise((400, 200), 80).convert("RGB")
    im.save(tmp_path / "a.png")
    d = pymupdf.open()
    p = d.new_page(width=500, height=500)
    p.draw_rect(p.rect, fill=(0.9, 0.9, 1), color=None)
    p.insert_image((50, 50, 450, 250), filename=tmp_path / "a.png")
    p.draw_bezier((100, 300), (150, 250), (200, 380), (300, 300), color=(1, 0, 0), width=4)
    d.save(tmp_path / "a.pdf")
    path, out = tmp_path / "a.pdf", tmp_path / "o.pdf"
    d = save(path, out, Edit("redact", ((100, 100, 200, 150), (180, 280, 220, 340))))
    pix = pymupdf.Pixmap(d, d[0].get_images()[0][0])
    inside = {pix.pixel(x, y) for x in range(55, 145, 9) for y in range(55, 95, 9)}
    assert len(inside) == 1  # sin rastro del ruido original
    a = pixels(src(out))
    assert not ((a[260:400, :, 0] > 200) & (a[260:400, :, 1] < 80)).any()  # la curva entera
    assert tuple(a[450, 450]) == tuple(pixels(src(path))[450, 450])  # el fondo sigue


def test_clean_metadata(make_pdf, tmp_path):
    path = make_pdf("a", 1)
    with pymupdf.open(path) as d:
        d.set_metadata({"author": SECRET, "title": SECRET})
        d.set_xml_metadata(f"<x>{SECRET}</x>")
        d.save(path + "x")
    save(path + "x", tmp_path / "o.pdf", clean=True)
    assert not leaks(tmp_path / "o.pdf")


# --- enlaces y marcadores ----------------------------------------------------------------


@pytest.mark.parametrize("own", [0, 90, 270])
def test_links(make_pdf, tmp_path, own):
    path, out = make_pdf("a", 3), tmp_path / "o.pdf"
    with pymupdf.open(path) as d:
        d[0].insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(10, 10, 60, 30), "uri": "https://viejo.es"})
        d[0].set_rotation(own)
        d.save(path + "x")
    path += "x"
    (old,) = engine.page_info(src(path), 0).links
    p = refs(path)
    box = (100, 200, 180, 220)
    first = PageRef(1, 0, p[0].size, edits=(
        Edit("unlink", (old.rect,)), Edit("link", (box,), text="https://nuevo.es"),
        Edit("link", ((100, 300, 180, 320),), page=(1, 2))))
    engine.build(Content((p[2], first, p[1]), {1: src(path)}), str(out))
    links = engine.page_info(src(out), 1).links
    assert {(x.uri, x.page) for x in links} == {("https://nuevo.es", -1), ("", 0)}
    assert next(x for x in links if x.uri).rect == pytest.approx(box, abs=0.5)


def test_custom_bookmarks(make_pdf, tmp_path):
    path, out = make_pdf("a", 3, toc=[[1, "Uno", 1], [2, "Dos", 2]]), str(tmp_path / "o.pdf")
    p = refs(path)
    auto = engine.outline(p, {1: src(path)})
    assert [(b.level, b.title, b.page) for b in auto] == [(1, "Uno", (1, 0)), (2, "Dos", (1, 1))]
    blank = PageRef(None, 5, (300, 300))
    marks = (Bookmark(1, "Ñ", (1, 2)), Bookmark(2, "Blanca", (None, 5)), Bookmark(1, "Fuera", (1, 0)))
    engine.build(Content((p[2], blank), {1: src(path)}, bookmarks=marks), out)
    with pymupdf.open(out) as d:
        assert d.get_toc() == [[1, "Ñ", 1], [2, "Blanca", 2]]
    engine.build(Content(p, {1: src(path)}, bookmarks=()), out)
    with pymupdf.open(out) as d:
        assert d.get_toc() == []


def test_line_box_ignores_huge_fonts(tmp_path):
    """Un espacio en una fuente de altura exagerada, o al final, no agranda el recuadro de la línea."""
    d = pymupdf.open()
    d.new_page().insert_text((72, 100), "Nombre:      ", fontsize=12)
    d.save(tmp_path / "a.pdf")
    (line,) = engine.page_info(src(tmp_path / "a.pdf"), 0).lines
    x0, y0, x1, y1 = line.rect
    assert y1 - y0 < 1.8 * 12 and x1 < 72 + pymupdf.get_text_length("Nombre:", fontsize=12) + 1


def test_every_output_is_redacted(tmp_path):
    """Dividir, comprimir, aplanar y pasar a Word parten de la página ya censurada."""
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 100), f"Dato {SECRET} visible", fontsize=12)
    box = tuple(p.search_for(SECRET)[0])
    d.save(tmp_path / "a.pdf")
    page = PageRef(1, 0, (595, 842), 0, (Edit("redact", (box,)),))
    content = Content((page,), {1: src(tmp_path / "a.pdf")})
    convert.compress(content, str(tmp_path / "comprimido.pdf"), "media")
    convert.flatten(content, str(tmp_path / "plano.pdf"))
    (tmp_path / "partes").mkdir()
    (part,) = engine.split(content, str(tmp_path / "partes"), [("p", [0])])
    for path in (tmp_path / "comprimido.pdf", tmp_path / "plano.pdf", tmp_path / "partes" / part):
        text = pymupdf.open(path)[0].get_text()
        assert "visible" in text and SECRET not in text
        assert not leaks(path)
    convert.to_docx(content, str(tmp_path / "a.docx"), True)
    with zipfile.ZipFile(tmp_path / "a.docx") as z:
        body = b"".join(z.read(n) for n in z.namelist())
    assert b"visible" in body and SECRET.encode() not in body
