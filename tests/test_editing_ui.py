"""Uso real del visor: ratón y teclado simulados."""
import pymupdf
import pytest
from forms import make_form
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_ui import app, wait, win  # noqa: F401

from euamopdf.core.edits import to_screen
from euamopdf.ui import signature

L = Qt.MouseButton.LeftButton


def at(win, x, y, row=0):
    ref = win.document.pages[row]
    x, y = to_screen(ref.size, ref.rotation, (x, y))
    page, k = win.viewer.page_rect(row), win.viewer.scale
    return QPoint(round(page.x() + x * k), round(page.y() + y * k))


def drag(win, a, b):
    port = win.viewer.viewport()
    QTest.mousePress(port, L, pos=a)
    QTest.mouseMove(port, (a + b) / 2)
    for p in ((a + b) / 2, b):  # QTest.mouseMove no lleva el botón pulsado
        win.viewer.editor.move(p.toPointF())
    QTest.mouseRelease(port, L, pos=b)


def click(win, p):
    QTest.mouseClick(win.viewer.viewport(), L, pos=p)


@pytest.fixture
def doc(win, app, make_pdf):  # noqa: F811
    win.open_files([make_pdf("a", 2)])
    wait(app, lambda: win.viewer.editor.info(0))
    return win


def test_highlight_select_move_delete(doc, app):  # noqa: F811
    e = doc.viewer.editor
    doc._tools["highlight"].trigger()
    drag(doc, at(doc, 74, 97), at(doc, 110, 97))
    (mark,) = doc.document.pages[0].edits
    assert mark.kind == "highlight" and 70 < mark.box[0] < 74 and mark.box[3] - mark.box[1] < 20
    doc._tools["select"].trigger()
    drag(doc, at(doc, 90, 97), at(doc, 140, 147))
    assert round(doc.document.pages[0].edits[0].box[1] - mark.box[1]) in (49, 50, 51)
    QTest.keyClick(doc.viewer, Qt.Key.Key_Delete)
    assert doc.document.pages[0].edits == () and len(doc.document.pages) == 2
    doc.a_undo.trigger()
    assert doc.document.pages[0].edits
    assert e.selected_edit() is None


def test_copy_text(doc):
    drag(doc, at(doc, 74, 97), at(doc, 110, 97))
    doc.a_copy.trigger()
    assert QApplication.clipboard().text() == "a-pag1."


def test_write_text_on_turned_page(doc, app, tmp_path):  # noqa: F811
    doc.thumbs.select([0])
    doc.a_right.trigger()
    doc._tools["text"].trigger()
    click(doc, at(doc, 200, 300))
    box = doc.viewer.editor._widget
    QTest.keyClicks(box, "Hola")
    QTest.keyClick(box, Qt.Key.Key_Return)
    QTest.keyClicks(box, "mundo")
    out = str(tmp_path / "o.pdf")
    assert doc._save_to(out)  # guardar recoge lo que se está escribiendo
    (text,) = doc.document.pages[0].edits
    assert text.text == "Hola\nmundo" and text.turn == 90 and doc._tools["select"].isChecked()
    with pymupdf.open(out) as d:
        assert "mundo" in d[0].get_text()
        line = next(l for b in d[0].get_text("dict")["blocks"] for l in b["lines"] if "Hola" in l["spans"][0]["text"])
        x, y = pymupdf.Point(line["dir"]) * pymupdf.Matrix(d[0].rotation_matrix.a, d[0].rotation_matrix.b,
                                                           d[0].rotation_matrix.c, d[0].rotation_matrix.d, 0, 0)
        assert round(x) == 1 and round(y) == 0  # derecho tal como se ve
    doc.viewer.editor.double_click(at(doc, text.box[0] + 3, text.box[1] + 3).toPointF())


def test_escape_discards_text(doc):
    doc._tools["text"].trigger()
    click(doc, at(doc, 200, 300))
    QTest.keyClicks(doc.viewer.editor._widget, "nada")
    QTest.keyClick(doc.viewer.editor._widget, Qt.Key.Key_Escape)
    assert not doc.document.pages[0].edits and not doc.isWindowModified()


def test_ink_and_signature(doc, monkeypatch, tmp_path):
    monkeypatch.setattr(signature, "stored_path", lambda: tmp_path / "datos" / "firma.png")
    doc._tools["ink"].trigger()
    drag(doc, at(doc, 100, 200), at(doc, 200, 250))
    assert doc.document.pages[0].edits[0].kind == "ink"

    def sign(dialog):
        QTest.mousePress(dialog.pad, L, pos=QPoint(50, 50))
        QTest.mouseMove(dialog.pad, QPoint(200, 100))
        dialog.pad.strokes[-1].append(QPoint(200, 100).toPointF())
        dialog.remember.setChecked(True)
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(signature.SignatureDialog, "exec", sign)
    doc._tools["image"].trigger()
    click(doc, at(doc, 300, 400))
    image = doc.document.pages[0].edits[1]
    assert image.kind == "image" and doc._tools["select"].isChecked()
    assert (tmp_path / "datos" / "firma.png").stat().st_mode & 0o077 == 0
    x1, y1 = image.box[2:]
    corner = at(doc, x1, y1)
    drag(doc, corner, corner + QPoint(40, 20))
    bigger = doc.document.pages[0].edits[1].box
    assert bigger[2] > x1 + 10 and bigger[:2] == pytest.approx(image.box[:2])
    ratio = lambda b: (b[2] - b[0]) / (b[3] - b[1])
    assert ratio(bigger) == pytest.approx(ratio(image.box))


def test_white_background_removed():
    im = QImage(40, 30, QImage.Format.Format_RGB888)
    im.fill(Qt.GlobalColor.white)
    for x in range(10, 20):
        im.setPixelColor(x, 15, Qt.GlobalColor.black)
    out = signature.trim(signature.drop_white(im))
    assert (out.width(), out.height()) == (10, 1)
    im.fill(Qt.GlobalColor.white)
    assert signature.trim(signature.drop_white(im)).isNull()


def test_fill_form(win, app, tmp_path):  # noqa: F811
    path = make_form(tmp_path / "f.pdf")
    win.open_files([path])
    e = win.viewer.editor
    wait(app, lambda: e.info(0))
    click(win, at(win, 200, 78))
    QTest.keyClicks(e._widget, "Ana")
    QTest.keyClick(e._widget, Qt.Key.Key_Tab)
    QTest.keyClicks(e._widget, "nota")
    click(win, at(win, 158, 218))
    click(win, at(win, 238, 258))
    click(win, at(win, 318, 258))
    assert dict(win.document.source_values(win.document.pages[0].source)) == {
        "datos.nombre": "Ana", "datos.notas": "nota", "acepto": "S#C3#AD", "turno": "noche"}
    click(win, at(win, 158, 218))
    assert dict(win.document.source_values(win.document.pages[0].source))["acepto"] == "Off"
    click(win, at(win, 200, 378))
    QTest.keyClicks(e._widget, "1234567")
    QTest.keyClick(e._widget, Qt.Key.Key_Return)
    out = str(tmp_path / "o.pdf")
    assert win._save_to(out)
    with pymupdf.open(out) as d:
        assert {w.field_name: w.field_value for w in d[0].widgets()}["codigo"] == "12345"
    win.a_undo.trigger()
    assert "codigo" not in dict(win.document.source_values(win.document.pages[0].source))


def test_password_kept_when_saving(win, make_pdf, tmp_path, monkeypatch):  # noqa: F811
    from euamopdf.core import engine
    from euamopdf.ui import window
    path = make_pdf("a", 2, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="clave", owner_pw="clave")
    monkeypatch.setattr(window.QInputDialog, "getText", lambda *a, **k: ("clave", True))
    win.open_files([path])
    win.thumbs.select([0])
    win.a_delete.trigger()
    out = str(tmp_path / "o.pdf")
    assert win._save_to(out)
    with pytest.raises(engine.PasswordNeeded):
        engine.inspect(out)
