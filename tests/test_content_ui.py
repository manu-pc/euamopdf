"""Modificar, censurar, enlazar y marcadores desde la ventana."""
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox
from test_editing_ui import L, at, click, drag
from test_ui import app, wait, win  # noqa: F401

from euamopdf.core.edits import Bookmark
from euamopdf.ui import editing, window
from euamopdf.ui.dialogs import clean_uri


@pytest.fixture
def doc(win, app, tmp_path):  # noqa: F811
    Image.new("RGB", (80, 40), "red").save(tmp_path / "r.png")
    Image.new("RGB", (40, 40), "blue").save(tmp_path / "b.png")
    d = pymupdf.open()
    for i in range(3):
        p = d.new_page()
        p.insert_text((72, 100), f"Factura numero {i + 1} de prueba", fontsize=12)
        p.insert_text((72, 130), "Datos privados aqui", fontsize=12)
    d[0].insert_image((100, 200, 260, 280), filename=tmp_path / "r.png")
    d[0].insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(300, 90, 400, 110), "uri": "https://viejo.es"})
    d.set_toc([[1, "Primera", 1], [2, "Segunda", 2]])
    d.save(tmp_path / "d.pdf")
    win.open_files([str(tmp_path / "d.pdf")])
    wait(app, lambda: win.viewer.editor.info(0))
    return win


def saved(doc, tmp_path, monkeypatch=None):
    out = str(tmp_path / "o.pdf")
    assert doc._save_to(out)
    return pymupdf.open(out)


def test_rewrite_line(doc, tmp_path):
    doc._tools["edit"].trigger()
    e = doc.viewer.editor
    click(doc, at(doc, 90, 97))
    assert e._widget.text() == "Factura numero 1 de prueba"
    e._widget.setText("Factura numero 1 de muestra")
    QTest.keyClick(e._widget, Qt.Key.Key_Return)
    (edit,) = doc.document.pages[0].edits
    assert edit.kind == "retext"
    click(doc, at(doc, 90, 97))  # volver a cambiarla parte de lo ya escrito
    assert e._widget.text().endswith("muestra")
    e._widget.setText("Factura numero 1 para muestra")
    QTest.keyClick(e._widget, Qt.Key.Key_Return)
    assert len(doc.document.pages[0].edits) == 1
    text = saved(doc, tmp_path)[0].get_text()
    assert "para muestra" in " ".join(text.split()) and "prueba" not in text
    click(doc, at(doc, 90, 97))
    e._widget.setText("Factura numero 1 de prueba")  # como estaba: desaparece el cambio
    QTest.keyClick(e._widget, Qt.Key.Key_Return)
    assert doc.document.pages[0].edits == ()


def test_drag_replace_and_delete_image(doc, tmp_path, monkeypatch):
    e = doc.viewer.editor
    doc._tools["edit"].trigger()
    click(doc, at(doc, 150, 240))
    assert e.selected_edit().kind == "reimage" and not doc.isWindowModified()  # señalar no cambia nada
    drag(doc, at(doc, 150, 240), at(doc, 250, 440))
    (edit,) = doc.document.pages[0].edits
    assert edit.rects[0] == pytest.approx((200, 400, 360, 480), abs=2)
    monkeypatch.setattr(window.QFileDialog, "getOpenFileName", lambda *a: (str(tmp_path / "b.png"), ""))
    doc._image_action("replace")
    pix = saved(doc, tmp_path)[0].get_pixmap()
    assert pix.pixel(280, 440) == (0, 0, 255) and pix.pixel(150, 240) == (255, 255, 255)
    monkeypatch.setattr(doc, "_ask_target", lambda *a: str(tmp_path / "original.png"))
    doc._image_action("save")
    assert Image.open(tmp_path / "original.png").size == (80, 40)
    QTest.keyClick(doc.viewer, Qt.Key.Key_Delete)
    assert not saved(doc, tmp_path)[0].get_images()
    doc.a_undo.trigger()
    assert doc.document.pages[0].edits[0].rects


def test_redact(doc, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.Yes)
    doc._tools["redact"].trigger()
    drag(doc, at(doc, 112, 127), at(doc, 145, 127))  # empieza en una palabra
    drag(doc, at(doc, 90, 190), at(doc, 180, 250))  # zona libre
    words, area = doc.document.pages[0].edits
    assert words.box[0] > 100 and area.box == pytest.approx((90, 190, 180, 250), abs=1.5)
    d = saved(doc, tmp_path)
    assert "privados" not in d[0].get_text() and "Datos" in d[0].get_text() and "aqui" in d[0].get_text()
    assert "privados" in d[1].get_text() and "no se podrá recuperar" in asked[0]
    assert d[0].get_pixmap().pixel(150, 240) == (0, 0, 0)


def test_links(doc, tmp_path, monkeypatch):
    answer = {}

    def fill(dialog):
        answer["dialog"] = dialog
        if "remove" in answer:
            dialog._remove()
        elif "page" in answer:
            dialog.page.setValue(answer["page"])
        else:
            dialog.uri.setText("nuevo.es")
            dialog.to_uri.setChecked(True)
        dialog.accept()
        return 1
    monkeypatch.setattr(editing.LinkDialog, "exec", fill)
    doc._tools["link"].trigger()
    drag(doc, at(doc, 74, 97), at(doc, 100, 97))
    answer["page"] = 3
    drag(doc, at(doc, 300, 500), at(doc, 400, 520))
    answer["remove"] = True
    click(doc, at(doc, 350, 100))
    doc.document.move([2], 0)  # el enlace interno sigue a su página
    doc._refresh()
    links = saved(doc, tmp_path)[1].get_links()
    assert {(x.get("uri"), x.get("page")) for x in links} == {("https://nuevo.es", None), (None, 0)} or \
        {(x.get("uri", ""), x["kind"]) for x in links} == {("https://nuevo.es", 2), ("", 1)}


def test_follow_link_asks_and_blocks(doc, monkeypatch):
    opened, shown = [], []
    monkeypatch.setattr(window.QDesktopServices, "openUrl", lambda u: opened.append(u.toString()))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: shown.append(a[2]) or QMessageBox.StandardButton.No)
    QTest.mouseClick(doc.viewer.viewport(), L, Qt.KeyboardModifier.ControlModifier, at(doc, 350, 100))
    assert "viejo.es" in shown[0] and not opened
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: shown.append(a[2]))
    doc._follow_link("file:///etc/passwd", -1)
    assert "seguridad" in shown[1] and not opened


def test_clean_uri():
    assert clean_uri("usc.es/a") == "https://usc.es/a" and clean_uri("a@b.es") == "mailto:a@b.es"
    assert clean_uri("HTTP://x.es") == "HTTP://x.es" and clean_uri("local:8080/x") == "https://local:8080/x"
    assert not any(map(clean_uri, ("", "javascript:alert(1)", "file:///etc", "https://", "dos palabras")))


def test_bookmarks(doc, tmp_path, monkeypatch, make_pdf):
    doc._dock.show()
    doc._load_bookmarks()
    panel = doc.bookmarks
    assert [(b.level, b.title) for b in panel.bookmarks()] == [(1, "Primera"), (2, "Segunda")]
    assert not doc.isWindowModified()
    monkeypatch.setattr(window.QInputDialog, "getText", lambda *a, **k: ("Tercera", True))
    doc.viewer.go_to(2)
    doc.add_bookmark()
    panel.tree.topLevelItem(0).setText(0, "Inicio")
    assert [(b.level, b.title) for b in doc.document.bookmarks] == [(1, "Inicio"), (2, "Segunda"), (2, "Tercera")]
    panel.tree.topLevelItem(0).setSelected(True)
    panel.delete()
    assert [(b.level, b.title) for b in doc.document.bookmarks] == [(1, "Segunda"), (1, "Tercera")]
    doc.a_undo.trigger()
    assert panel.tree.topLevelItem(0).text(0) == "Inicio"
    doc.insert_files([make_pdf("b", 1, toc=[[1, "Ajeno", 1]])], 0)
    assert doc.document.bookmarks[-1].title == "Ajeno"
    assert saved(doc, tmp_path).get_toc()[0] == [1, "Inicio", 2]


def test_two_blank_pages_are_distinct(doc):
    doc.insert_blank()
    doc.insert_blank()
    blanks = [r for r in doc.document.pages if r.source is None]
    assert len({r.index for r in blanks}) == 2
    doc.document.set_bookmarks([Bookmark(1, "x", (None, blanks[0].index))])


def test_clean_metadata_action(doc, tmp_path):
    doc.a_clean.trigger()
    assert doc.document.clean and doc.isWindowModified()
    assert not saved(doc, tmp_path).metadata["producer"]
