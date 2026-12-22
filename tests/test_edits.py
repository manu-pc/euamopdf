import shutil
import subprocess

import numpy as np
import pikepdf
import pymupdf
import pytest
from forms import make_form
from PIL import Image

from euamopdf.core import convert, engine
from euamopdf.core.document import Content, Document, PageRef, Source
from euamopdf.core.edits import (Edit, Protection, from_screen, line_rects, select_words, to_screen, turn_rect,
                                 words_text)

FILLED = {"datos.nombre": "José Ñúñez €", "datos.notas": "una\ndos", "acepto": "S#C3#AD", "turno": "tarde",
          "curso": "2", "centro": "Ñandú", "codigo": "A1B2C"}


def values(sid):
    return tuple(((sid, k), v) for k, v in sorted(FILLED.items()))


def source(path, sid=1):
    return Source(sid, path, "x.pdf")


def ref(path, sid=1, **k):
    return PageRef(sid, 0, engine.inspect(path).sizes[0], **k)


def pixels(r):
    w, h, stride, data = r
    return np.frombuffer(data, np.uint8).reshape(h, stride)[:, :w * 3].astype(int)


def test_coordinates():
    size = (100, 200)
    for turn in (0, 90, 180, 270):
        assert from_screen(size, turn, to_screen(size, turn, (10, 30))) == (10, 30)
    assert to_screen(size, 90, (0, 0)) == (200, 0)  # la esquina superior izquierda pasa a la derecha
    assert turn_rect(to_screen, size, 90, (10, 20, 30, 60)) == (140, 10, 180, 30)


def test_word_selection(make_pdf):
    path = make_pdf("a", 1)
    with pymupdf.open(path) as d:
        d[0].insert_text((72, 300), ["uno dos tres", "cuatro cinco"])
        d.save(path + "x")
    words = engine.page_info(source(path + "x"), 0).words
    middle = lambda t: next(((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) for w in words if w[4] == t)
    chosen = select_words(words, middle("cuatro"), middle("dos"))
    assert words_text(words, chosen) == "dos tres\ncuatro" and len(line_rects(words, chosen)) == 2
    assert select_words((), (0, 0), (1, 1)) == []


@pytest.fixture
def edits(tmp_path):
    image = str(tmp_path / "firma.png")
    im = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    im.paste((0, 0, 160, 255), (0, 0, 60, 60))
    im.save(image)
    w, h = engine.text_size("Texto ñ\nAlto", 14)
    return (Edit("highlight", ((55, 70, 100, 90),), "#ffe000"), Edit("underline", ((55, 290, 100, 305),), "#0000ff"),
            Edit("strikeout", ((55, 250, 100, 265),), "#ff0000"), Edit("note", ((20, 20, 40, 40),), "#ffcc00", "Ojo ñ"),
            Edit("ink", color="#008000", size=3, strokes=(((420, 100), (460, 150), (500, 90)),)),
            Edit("ink", color="#008000", size=6, strokes=(((300, 30),),)),
            Edit("text", ((300, 420, 300 + w, 420 + h),), "#aa0000", "Texto ñ\nAlto", 14),
            Edit("text", ((500, 300, 500 + h, 300 + w),), "#aa0000", "Texto ñ\nAlto", 14, turn=90),
            Edit("image", ((420, 200, 540, 260),), path=image))


@pytest.mark.parametrize("own", [0, 90, 180, 270])
@pytest.mark.parametrize("extra", [0, 90])
def test_preview_equals_saved(tmp_path, edits, own, extra):
    path, out = make_form(tmp_path / "f.pdf", own), str(tmp_path / "o.pdf")
    r = ref(path, rotation=extra, edits=edits)
    engine.build(Content((r,), {1: source(path)}, values=values(1)), out)
    with pikepdf.open(out) as p:
        assert not p.check_pdf_syntax()
    preview = pixels(engine.render(source(path), 0, extra, 1, edits, tuple(FILLED.items())))
    assert (abs(preview - pixels(engine.render(source(out), 0, 0, 1))) > 40).mean() < 0.001
    if own == extra == 0:  # y cada cosa está donde toca y del color elegido
        at = lambda x, y: tuple(preview[y][x * 3:x * 3 + 3])
        assert at(58, 73)[2] < 60 and at(430, 205)[2] > 120 and at(430, 205)[0] < 40 and at(460, 149)[1] > 90
        assert at(158, 250 + 8) == (255, 255, 255) and sum(at(238, 258)) < 100  # turno: solo «tarde»


def test_rotated_page_shows_edits_in_place(tmp_path, edits):
    """Las coordenadas son de la página vista: con /Rotate propio, el resultado es el mismo dibujo."""
    blank = {}
    for own in (0, 90, 180, 270):
        d = pymupdf.open()
        d.new_page(width=842 if own % 180 else 595, height=595 if own % 180 else 842).set_rotation(own)
        path = str(tmp_path / f"b{own}.pdf")
        d.save(path)
        blank[own] = pixels(engine.render(source(path), 0, 0, 1, edits[4:]))
    for own in (90, 180, 270):
        assert (abs(blank[own] - blank[0]) > 120).mean() < 0.002


def test_form_values_saved(tmp_path):
    path, out = make_form(tmp_path / "f.pdf"), str(tmp_path / "o.pdf")
    engine.build(Content((ref(path),), {1: source(path)}, values=values(1)), out)
    got = {f.name: f.value for f in engine.page_info(source(out), 0).fields if f.kind != "radio"}
    assert got == {k: v for k, v in FILLED.items() if k != "turno"}
    with pikepdf.open(out) as p:
        turno = next(f for f in p.Root.AcroForm.Fields if f.get("/T") == "turno")
        assert turno.V == "/tarde" and [k.AS for k in turno.Kids] == ["/Off", "/tarde", "/Off"]
    if shutil.which("pdftotext"):  # otro lector ve lo mismo, y del desplegable el texto, no el código
        text = subprocess.run(["pdftotext", "-layout", out, "-"], capture_output=True, text=True).stdout
        assert "José Ñúñez €" in text and "Segundo" in text


def test_same_field_name_in_two_sources(tmp_path):
    a, b, out = make_form(tmp_path / "a.pdf"), make_form(tmp_path / "b.pdf"), str(tmp_path / "o.pdf")
    vals = (((1, "datos.nombre"), "Ana"), ((2, "datos.nombre"), "Luis"))
    engine.build(Content((ref(a), ref(b, 2)), {1: source(a), 2: source(b, 2)}, values=vals), out)
    with pymupdf.open(out) as d:
        assert "Ana" in d[0].get_text() and "Luis" in d[1].get_text() and "Ana" not in d[1].get_text()


def test_flatten(tmp_path, edits):
    path, out = make_form(tmp_path / "f.pdf"), str(tmp_path / "o.pdf")
    assert convert.flatten(Content((ref(path, edits=edits),), {1: source(path)}, values=values(1)), out)
    with pymupdf.open(out) as d:
        assert not d.is_form_pdf and not list(d[0].annots()) and "José Ñúñez" in d[0].get_text()


def test_protection(make_pdf, tmp_path):
    path, out = make_pdf("a", 2), str(tmp_path / "o.pdf")
    pages = tuple(PageRef(1, i, s) for i, s in enumerate(engine.inspect(path).sizes))
    content = Content(pages, {1: source(path)}, protection=Protection("abrir", "dueño", can_print=False))
    assert "abrir" not in repr(content)
    for save in (lambda: engine.build(content, out), lambda: convert.compress(content, out, "media"),
                 lambda: convert.flatten(content, out)):
        save()
        with pytest.raises(engine.PasswordNeeded):
            engine.inspect(out)
        with pikepdf.open(out, password="abrir") as p:
            assert p.encryption.R == 6 and not p.allow.print_highres and p.allow.extract
    # Las exportaciones a otros formatos no necesitan contraseña.
    assert len(convert.to_images(content, str(tmp_path), ["1", "2"], "png", 50)) == 2


def test_document_edits_undo():
    d = Document([PageRef(1, 0, (100, 100)), PageRef(1, 1, (100, 100))])
    e = Edit("note", ((0, 0, 20, 20),), text="a")
    assert d.add_edit(1, e) == 0
    d.move([1], 0)
    assert d.pages[0].edits == (e,)
    d.change_edit(0, 0, e.moved(5, 5))
    assert d.pages[0].edits[0].box == (5, 5, 25, 25)
    d.change_edit(0, 0, None)
    d.undo()
    assert d.pages[0].edits
    d.set_value(1, "x", "1")
    d.set_value(1, "x", "2")
    assert d.source_values(1) == (("x", "2"),) and d.source_values(2) == ()
