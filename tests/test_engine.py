import os
import re
import stat

import pikepdf
import pymupdf
import pytest

from euamopdf.core import engine
from euamopdf.core.document import Content, PageRef, Source
from euamopdf.core.marks import HeaderFooter, Marks, Watermark, resolve


def build(refs, sources, out, marks=(), **more):
    engine.build(Content(tuple(refs), sources, tuple(marks), **more), out)


class Srcs:
    def __init__(self):
        self.map = {}

    def add(self, path, password=""):
        sid = len(self.map) + 1
        self.map[sid] = Source(sid, path, os.path.basename(path), password)
        return [PageRef(sid, i, s) for i, s in enumerate(engine.inspect(path, password).sizes)]


@pytest.fixture
def srcs():
    return Srcs()


def texts(path):
    with pymupdf.open(path) as d:
        return [p.get_text().strip().rstrip(".") for p in d]


def valid(path):
    with pikepdf.open(path) as p:
        assert not p.check_pdf_syntax()


def test_combine_reorder_duplicate_blank(make_pdf, srcs, tmp_path):
    a, b, c = (srcs.add(make_pdf(n, 3)) for n in "abc")
    turned = PageRef(a[0].source, 0, a[0].size, 90)
    refs = [b[2], a[0], c[1], turned, a[2], PageRef(None, 0, (300, 400)), a[0]]
    out = str(tmp_path / "out.pdf")
    build(refs, srcs.map, out)
    assert texts(out) == ["b-pag3", "a-pag1", "c-pag2", "a-pag1", "a-pag3", "", "a-pag1"]
    with pymupdf.open(out) as d:
        assert [p.rotation for p in d] == [0, 0, 0, 90, 0, 0, 0]
        assert d[5].rect.br == (300, 400)
    valid(out)


def test_deleted_page_content_is_gone(make_pdf, srcs, tmp_path):
    refs = srcs.add(make_pdf("a", 3))
    out = str(tmp_path / "out.pdf")
    build([refs[0], refs[2]], srcs.map, out)
    with pymupdf.open(out) as d:
        streams = b"".join(d.xref_stream(x) or b"" for x in range(1, d.xref_length()) if d.xref_is_stream(x))
    hexed = b"".join(re.findall(rb"<([0-9a-f]+)>", streams))
    assert b"a-pag3".hex().encode() in hexed and b"a-pag2".hex().encode() not in hexed


def test_toc_follows_pages(make_pdf, srcs, tmp_path):
    a = srcs.add(make_pdf("a", 4, toc=[[1, "Uno", 1], [2, "Uno.1", 2], [1, "Dos", 3], [2, "Dos.1", 4]]))
    out = str(tmp_path / "out.pdf")
    build([a[3], a[2], a[1]], srcs.map, out)  # sin "Uno": su hijo sube de nivel
    with pymupdf.open(out) as d:
        assert d.get_toc() == [[1, "Uno.1", 3], [1, "Dos", 2], [2, "Dos.1", 1]]
    b = srcs.add(make_pdf("b", 1))
    build(a + b, srcs.map, out)
    with pymupdf.open(out) as d:
        assert d.get_toc()[0] == [1, "a", 1] and d.get_toc()[1] == [2, "Uno", 1] and d.get_toc()[-1] == [1, "b", 5]
    assert engine.chapters(Content(tuple(a), srcs.map)) == [("Uno", [0, 1]), ("Dos", [2, 3])]


def test_internal_links_survive(make_pdf, srcs, tmp_path):
    path = make_pdf("a", 3)
    with pymupdf.open(path) as d:
        d[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(0, 0, 50, 50), "page": 2, "to": pymupdf.Point(0, 0)})
        d.save(path + "x")
    os.replace(path + "x", path)
    b, a = srcs.add(make_pdf("b", 1)), srcs.add(path)
    out = str(tmp_path / "out.pdf")
    build([a[2], a[0]], srcs.map, out)
    with pymupdf.open(out) as d:
        assert d[1].get_links()[0]["page"] == 0
    build([b[0], a[2], a[0]], srcs.map, out)
    with pymupdf.open(out) as d:
        assert d[2].get_links()[0]["page"] == 1


def test_form_fields_survive_merge(make_pdf, srcs, tmp_path):
    path = make_pdf("f", 2)
    with pymupdf.open(path) as d:
        w = pymupdf.Widget()
        w.field_name, w.field_type, w.rect, w.field_value = "nombre", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(72, 200, 200, 220), "Ana"
        d[1].add_widget(w)
        d.save(path + "x")
    os.replace(path + "x", path)
    b, f = srcs.add(make_pdf("b", 1)), srcs.add(path)
    out = str(tmp_path / "out.pdf")
    for refs, page in (([f[1], b[0]], 0), ([b[0], f[1]], 1)):
        build(refs, srcs.map, out)
        with pymupdf.open(out) as d:
            assert d.is_form_pdf == 1
            assert [w.field_value for w in d[page].widgets()] == ["Ana"]


def test_untouched_is_byte_identical(make_pdf, srcs, tmp_path):
    path = make_pdf("a", 3)
    out = tmp_path / "out.pdf"
    build(srcs.add(path), srcs.map, str(out))
    assert out.read_bytes() == open(path, "rb").read()


def test_password(make_pdf, srcs, tmp_path):
    path = make_pdf("a", 2, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="clave", owner_pw="clave")
    for pw in ("", "mala"):
        with pytest.raises(engine.PasswordNeeded):
            engine.inspect(path, pw)
    out = str(tmp_path / "out.pdf")
    refs = srcs.add(path, "clave")
    assert engine.inspect(path, "clave").encrypted
    build(refs, srcs.map, out)
    assert texts(out) == ["a-pag1", "a-pag2"]


def test_failed_save_keeps_original(make_pdf, srcs, tmp_path, monkeypatch):
    refs = srcs.add(make_pdf("a", 2))
    folder = tmp_path / "destino"
    folder.mkdir()
    target = folder / "x.pdf"
    target.write_bytes(b"original")

    def boom(*a, **k):
        raise OSError(28, "No queda espacio")
    monkeypatch.setattr(engine, "_compose", boom)
    with pytest.raises(engine.PdfError):
        build(refs[::-1], srcs.map, str(target))
    assert target.read_bytes() == b"original" and os.listdir(folder) == ["x.pdf"]


def test_save_keeps_mode_and_symlink(make_pdf, srcs, tmp_path):
    refs = srcs.add(make_pdf("a", 2))
    real, link = tmp_path / "real.pdf", tmp_path / "link.pdf"
    real.write_bytes(b"x")
    real.chmod(0o600)
    link.symlink_to(real)
    build(refs[::-1], srcs.map, str(link))
    assert link.is_symlink() and stat.S_IMODE(real.stat().st_mode) == 0o600
    assert texts(real) == ["a-pag2", "a-pag1"]


def test_split_never_overwrites(make_pdf, srcs, tmp_path):
    refs = srcs.add(make_pdf("a", 3))
    folder = tmp_path / "partes"
    folder.mkdir()
    (folder / "x_y.pdf").write_bytes(b"mio")
    files = engine.split(Content(tuple(refs), srcs.map), str(folder), [("x/y", [0]), ("x/y", [1, 2])])
    assert [os.path.basename(f) for f in files] == ["x_y (2).pdf", "x_y (3).pdf"]
    assert (folder / "x_y.pdf").read_bytes() == b"mio" and texts(files[1]) == ["a-pag2", "a-pag3"]


def test_not_a_pdf(tmp_path):
    for name, data in (("vacio", b""), ("texto", b"hola, no soy un pdf")):
        p = tmp_path / f"{name}.pdf"
        p.write_bytes(data)
        with pytest.raises(engine.PdfError):
            engine.inspect(str(p))


def test_render_rotation(make_pdf, srcs):
    src = srcs.map[srcs.add(make_pdf("a", 1))[0].source]
    assert engine.render(src, 0, 0, 0.5)[:2] == (298, 421)
    assert engine.render(src, 0, 90, 0.5)[:2] == (421, 298)


def test_layers_attachments_and_lang_survive(make_pdf, srcs, tmp_path):
    path = make_pdf("a", 3)
    with pymupdf.open(path) as d:
        d.add_ocg("capa", on=False)
        d.embfile_add("datos.txt", b"hola")
        d.set_language("es")
        d.save(path + "x")
    os.replace(path + "x", path)
    out = str(tmp_path / "out.pdf")
    build(srcs.add(path)[::-1], srcs.map, out)
    with pymupdf.open(out) as d:
        assert [g["name"] for g in d.get_ocgs().values()] == ["capa"]
        assert d.embfile_get("datos.txt") == b"hola" and d.language == "es"


@pytest.mark.parametrize("own", [0, 90, 180, 270])
@pytest.mark.parametrize("extra", [0, 90])
def test_marks_match_preview(make_pdf, srcs, tmp_path, own, extra):
    """Lo guardado coincide con lo que se ve: capa previa sobre la página, con giros y recortes."""
    import numpy as np
    path = make_pdf("a", 1, size=(400, 600))
    with pymupdf.open(path) as d:
        d[0].set_mediabox(pymupdf.Rect(-30, -40, 370, 560))
        d[0].set_cropbox(pymupdf.Rect(20, 50, 360, 540))
        d[0].set_rotation(own)
        d.save(path + "x")
    os.replace(path + "x", path)
    ref = srcs.add(path)[0]
    ref = PageRef(ref.source, 0, ref.size, extra)
    marks = resolve(Marks(HeaderFooter(("Título ñ", "", "€", "", "Página {n} de {total}", "")), Watermark("BORRADOR")), 0, 7)
    out = str(tmp_path / "out.pdf")
    build([ref], srcs.map, out, [marks])
    valid(out)
    plain = engine.render(srcs.map[1], 0, extra, 2)
    layer = engine.render_marks(ref.view_size, marks, 2)
    final = engine.render(Source(9, out, ""), 0, 0, 2)
    assert plain[:2] == layer[:2] == final[:2]
    get = lambda r, n: np.frombuffer(r[3], np.uint8).reshape(r[1], r[2])[:, :r[0] * n].reshape(r[1], r[0], n).astype(int)
    a = get(layer, 4)
    expected = a[..., :3] + get(plain, 3) * (255 - a[..., 3:]) // 255
    assert (abs(expected - get(final, 3)).max(2) > 90).mean() < 0.002
    with pymupdf.open(out) as d:
        assert "Página 1 de 7" in d[0].get_text() and "Título ñ" in d[0].get_text()


def test_marks_after_unbalanced_content(make_pdf, srcs, tmp_path):
    path = make_pdf("a", 1)
    with pymupdf.open(path) as d:
        x = d[0].get_contents()[0]
        d.update_stream(x, b"0.1 0 0 0.1 0 0 cm " + d.xref_stream(x))
        d.save(path + "x")
    out = str(tmp_path / "out.pdf")
    build(srcs.add(path + "x"), srcs.map, out, [resolve(Marks(HeaderFooter()), 0, 1)])
    with pymupdf.open(out) as d:
        word = d[0].get_text("words")[-1]
    assert word[4] == "1" and 290 < word[0] < 300 and 800 < word[1] < 815
