"""Las herramientas desde la ventana."""
import os

import pymupdf
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox
from test_editing_ui import at, click, drag
from test_tools import LINES, make_certificate, needs_ocr, scan  # noqa: F401
from test_ui import app, wait, win  # noqa: F401

from euamopdf.core import batch, engine, sign
from euamopdf.core.edits import Field
from euamopdf.ui import tools, window


@pytest.fixture
def told(win, monkeypatch):  # noqa: F811
    said = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: said.append(a[2]))
    return said


@needs_ocr
def test_recognise_then_select_and_undo(win, app, scan, monkeypatch, told):  # noqa: F811
    monkeypatch.setattr(window.OcrDialog, "exec", lambda self: 1)
    win.open_files([scan])
    win.a_ocr.trigger()
    e = win.viewer.editor
    wait(app, lambda: e.info(0) and e.info(0).words)
    drag(win, at(win, 75, 97), at(win, 330, 97))
    assert e.selected_text() == LINES[0]
    win.a_undo.trigger()
    assert not win.document.pages[0].edits
    wait(app, lambda: e.info(0))
    assert not e.info(0).words


def test_recognise_without_tesseract(win, make_pdf, monkeypatch, told):  # noqa: F811
    monkeypatch.setattr(window.ocr, "languages", lambda: [])
    win.open_files([make_pdf("a", 1)])
    win.a_ocr.trigger()
    assert "apt install" in told[0]


def test_sign_and_verify(win, make_pdf, tmp_path, monkeypatch, told):  # noqa: F811
    cert, out = make_certificate(tmp_path / "c.p12"), str(tmp_path / "f.pdf")

    def fill(dialog):
        dialog.path.setText(cert)
        dialog.password.setText("mal")
        dialog.accept()
        assert "contraseña" in dialog.error.text() and not dialog.result()
        dialog.password.setText("clavé")
        dialog.corner.setCurrentIndex(1)
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(window.SignDialog, "exec", fill)
    monkeypatch.setattr(win, "_ask_target", lambda *a: out)
    win.open_files([make_pdf("a", 2)])
    win.a_verify.trigger()
    assert "no tiene firmas" in told[-1]
    win.a_sign.trigger()
    assert out in told[-1]
    win.open_files([out])
    win.a_verify.trigger()
    assert "Iñaki Peña" in told[-1] and "no ha cambiado" in told[-1] and "sin confirmar" in told[-1]


def test_describe_bad_signatures(win):  # noqa: F811
    from datetime import datetime, timezone
    s = sign.Signature("Ana", "FNMT", datetime.now(timezone.utc), False, False, False, True)
    assert "✗" in win._describe_signature(s) and "autoridad reconocida" in win._describe_signature(s)


def test_compare_window(win, app, make_pdf, tmp_path, monkeypatch, told):  # noqa: F811
    a, b = make_pdf("a", 2), make_pdf("b", 2)
    win.open_files([a])
    monkeypatch.setattr(window.QFileDialog, "getOpenFileName", lambda *x: (b, ""))
    win.a_compare.trigger()
    w = win._compare_window
    assert w.list.count() >= 2 and not win.isWindowModified() and len(win.document.pages) == 2
    monkeypatch.setattr(tools.QFileDialog, "getSaveFileName", lambda *x: (str(tmp_path / "r"), ""))
    w._save()
    assert "a, página 1" in pymupdf.open(tmp_path / "r.pdf")[0].get_text()
    w.close()


def test_create_field(win, app, make_pdf, tmp_path, monkeypatch):  # noqa: F811
    def fill(dialog):
        dialog.name.setText("nombre")
        dialog.value_.setText("Ana")
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(tools.FieldDialog, "exec", fill)
    win.open_files([make_pdf("a", 1)])
    wait(app, lambda: win.viewer.editor.info(0))
    win._tools["field"].trigger()
    drag(win, at(win, 100, 200), at(win, 300, 225))
    (edit,) = win.document.pages[0].edits
    assert edit.field.name == "nombre" and edit.box == pytest.approx((100, 200, 300, 225), abs=1.5)
    win._tools["select"].trigger()
    click(win, at(win, 200, 212))
    assert win.viewer.editor.selected_edit() == edit
    drag(win, at(win, 300, 225), at(win, 350, 260))  # por la esquina, se estira en las dos direcciones
    assert win.document.pages[0].edits[0].box == pytest.approx((100, 200, 350, 260), abs=2.5)
    out = str(tmp_path / "o.pdf")
    assert win._save_to(out)
    (w,) = pymupdf.open(out)[0].widgets()
    assert (w.field_name, w.field_value) == ("nombre", "Ana")
    QTest.keyClick(win.viewer, Qt.Key.Key_Delete)
    assert not win.document.pages[0].edits


def test_field_dialog_checks(app):  # noqa: F811
    d = tools.FieldDialog(Field("campo 1", "text", (0,) * 4, ""), {"ya"})
    for name in ("", "a.b", "ya"):
        d.name.setText(name)
        d.accept()
        assert d.error.text() and not d.result()
    d.name.setText("curso")
    d.kind.setCurrentIndex(d.kind.findData("combo"))
    d.accept()
    assert "opciones" in d.error.text()
    d.options.setText("A; B; A;")
    d.accept()
    assert d.result() and d.value().choices == (("A", "A"), ("B", "B"))


def test_batch_dialog_and_recipes(win, make_pdf, tmp_path, monkeypatch, told):  # noqa: F811
    monkeypatch.setattr(tools, "recipes_folder", lambda: tmp_path / "recetas")
    monkeypatch.setattr(tools.QInputDialog, "getText", lambda *a: ("mi/receta", True))
    out = tmp_path / "salida"
    out.mkdir()
    a, b = make_pdf("a", 1), make_pdf("b", 1)

    def fill(dialog):
        dialog.accept()
        assert "Añade" in dialog.error.text()
        dialog.files.add([a, b, a, str(tmp_path / "x.exe")])
        assert dialog.files.count() == 2
        dialog.folder.setText(str(out))
        dialog.output.setCurrentIndex(dialog.output.findData("jpg"))
        dialog.dpi.setValue(72)
        dialog._save_recipe()
        saved = dialog.recipe()
        dialog.show_recipe(batch.Recipe())
        assert dialog.recipe() != saved
        dialog.recipes.setCurrentIndex(dialog.recipes.findText("mireceta"))
        dialog._load_recipe()
        assert dialog.recipe() == saved
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(window.BatchDialog, "exec", fill)
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.text()))
    win.a_batch.trigger()
    assert "2 de 2" in shown[0] and sorted(os.listdir(out)) == ["a 1.jpg", "b 1.jpg"]


def test_export_pdfa_error_is_shown(win, make_pdf, tmp_path, monkeypatch):  # noqa: F811
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: shown.append(a[2]))
    monkeypatch.setattr(win, "_ask_target", lambda *a: str(tmp_path / "o.pdf"))
    monkeypatch.setattr(win, "_run", lambda *a, **k: (_ for _ in ()).throw(engine.PdfError("falta algo")))
    win.document.insert(0, [window.PageRef(None, 1, (100, 100))])
    win.export_pdfa()
    assert shown == ["falta algo"] and not (tmp_path / "o.pdf").exists()
