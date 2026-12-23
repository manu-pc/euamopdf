"""Buscar, censurar todas, imprimir y ayuda."""
import os

import pymupdf
import pytest
from forms import make_form
from PySide6.QtCore import QMarginsF, QSizeF, Qt
from PySide6.QtGui import QPageSize
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QTextBrowser
from test_content import leaks, refs, src
from test_ui import app, wait, win  # noqa: F401

from euamopdf.core import engine, search
from euamopdf.core.document import PageRef
from euamopdf.core.edits import Edit
from euamopdf.ui import printing


@pytest.fixture
def book(tmp_path):
    d = pymupdf.open()
    for i in range(3):
        p = d.new_page()
        p.insert_text((72, 100), f"Informe de Pérez, página {i + 1}", fontsize=12)
        p.insert_text((72, 120), "firmado por PEREZ y otra", fontsize=12)
        p.insert_text((72, 136), "vez más tarde", fontsize=12)
    d[1].set_rotation(90)
    d.save(tmp_path / "b.pdf")
    engine._cache.clear()
    return str(tmp_path / "b.pdf")


def look(path, text, pages=None, values=None):
    return search.search(pages or refs(path), {1: src(path)}, values or {}, text)


def test_search_ignores_case_accents_and_lines(book):
    assert [r for r, _ in look(book, "pérez")] == [0, 0, 1, 1, 2, 2]
    (_, rects), *_ = look(book, "Pérez")
    start = 72 + pymupdf.get_text_length("Informe de ", fontsize=12)
    assert rects[0][0] == pytest.approx(start, abs=0.5)
    assert rects[0][2] == pytest.approx(start + pymupdf.Font("helv").text_length("Pérez", 12), abs=0.5)
    two = look(book, "otra  VEZ")
    assert len(two) == 3 and all(len(r) == 2 for _, r in two)  # una caja por línea
    (_, turned) = next(x for x in look(book, "informe") if x[0] == 1)
    assert turned[0][3] - turned[0][1] > turned[0][2] - turned[0][0]  # en la página girada va en vertical
    assert look(book, "nada de esto") == [] == look(book, "  ")


def test_search_sees_unsaved_changes(book, tmp_path):
    pages = refs(book)
    old = "firmado por PEREZ y otra"
    line = next(x for x in engine.page_info(src(book), 0).lines if x.text == old)
    first = PageRef(1, 0, pages[0].size, edits=(Edit("retext", (line.rect,), text="firmado por Souto y otra", old=old),
                                              Edit("text", ((300, 300, 400, 320),), text="Perez", size=12)))
    blank = PageRef(None, 1, (300, 300), edits=(Edit("text", ((30, 30, 100, 50),), text="Pérez", size=12),))
    assert [r for r, _ in look(book, "perez", (first, blank))] == [0, 0, 1]
    form = make_form(tmp_path / "f.pdf")
    engine._cache.clear()
    assert len(look(form, "maría", values={1: (("datos.nombre", "Ana MARIA"),)})) == 1


def test_find_bar(win, app, book):  # noqa: F811
    win.open_files([book])
    win.a_find.trigger()
    bar = win.find
    assert bar.isVisible()
    QTest.keyClicks(bar.text, "perez")
    QTest.keyClick(bar.text, Qt.Key.Key_Return)
    assert bar.label.text() == "1 de 6"
    for _ in range(4):
        win.a_next.trigger()
    assert bar.label.text() == "5 de 6"
    rect = win.viewer.editor._view_rect(2, win.viewer.found[4][1][0])
    assert win.viewer.viewport().rect().contains(rect.toRect())
    win.a_previous.trigger()
    assert bar.current == 3
    win.a_right.trigger()  # sin nada seleccionado no cambia nada
    win.document.delete([0])
    win._refresh()
    assert not win.viewer.found and bar.label.text() == ""
    QTest.keyClick(bar.text, Qt.Key.Key_Return)
    assert bar.count == 4
    QTest.keyClick(bar.text, Qt.Key.Key_Escape)
    assert not bar.isVisible() and not win.viewer.found


def test_redact_all(win, book, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.StandardButton.Yes)
    win.open_files([book])
    win.find.start("Pérez")
    win.find.step(1)
    win.find.redact.click()
    assert all(len(p.edits) == 1 for p in win.document.pages)
    out = str(tmp_path / "o.pdf")
    assert win._save_to(out)
    assert not leaks(out, "Pérez") and not leaks(out, "PEREZ")
    text = pymupdf.open(out)[1].get_text()
    assert "Informe de" in text and "firmado por" in text and "y otra" in text
    win.find.step(1)
    assert win.find.count == 0
    win.a_undo.trigger()
    assert not any(p.edits for p in win.document.pages)


@pytest.fixture
def paper(tmp_path, monkeypatch):
    """Impresora que escribe un PDF, sin diálogo ni impresora real."""
    def use(rows):
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(str(tmp_path / "papel.pdf"))
        printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        printer.setPageMargins(QMarginsF(5, 5, 5, 5))
        monkeypatch.setattr(printing, "ask", lambda *a: (printer, rows))
        return str(tmp_path / "papel.pdf")
    return use


def test_print(win, book, paper):  # noqa: F811
    win.open_files([book])
    out = paper([2, 1])
    win.a_print.trigger()
    with pymupdf.open(out) as d:
        assert len(d) == 2 and all(p.rect.width < p.rect.height for p in d)  # la apaisada, girada en el papel
        for p in d:
            pix = p.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY)
            data = bytes(pix.samples)
            dark = [i for i, v in enumerate(data) if v < 100]
            xs, ys = [i % pix.stride for i in dark], [i // pix.stride for i in dark]
            assert len(dark) > 200
            if p.number == 0:
                assert 0.05 * pix.width < min(xs) and max(xs) < 0.6 * pix.width and max(ys) < 0.3 * pix.height
    assert not [x for x in os.listdir(win.session.folder) if os.path.isdir(os.path.join(win.session.folder, x))]


def test_print_shrinks_big_pages(win, tmp_path, paper):  # noqa: F811
    d = pymupdf.open()
    p = d.new_page(width=1684, height=2384)
    p.draw_rect((10, 10, 1674, 2374), width=20)
    d.save(tmp_path / "a1.pdf")
    win.open_files([str(tmp_path / "a1.pdf")])
    out = paper([0])
    win.a_print.trigger()
    pix = pymupdf.open(out)[0].get_pixmap(colorspace=pymupdf.csGRAY)
    row = [pix.pixel(x, pix.height // 2)[0] for x in range(pix.width)]
    assert min(row[10:60]) < 100 and min(row[-60:-10]) < 100  # se ven los dos bordes


def test_manual_and_about(win, monkeypatch):  # noqa: F811
    win.a_help.trigger()
    text = win._manual.findChild(QTextBrowser).toPlainText()
    assert "Censurar" in text and "Ctrl+F" in text
    win._manual.close()
    shown = []
    monkeypatch.setattr(QMessageBox, "about", lambda *a: shown.append(a[2]))
    win.a_about.trigger()
    assert "AGPL" in shown[0] and "0.1.0" in shown[0]


def test_shortcuts_are_unique(win):  # noqa: F811
    from collections import Counter

    from PySide6.QtGui import QAction
    keys = Counter(k.toString() for a in win.findChildren(QAction) for k in a.shortcuts())
    assert not [k for k, n in keys.items() if n > 1]


def test_self_check(capsys):
    from euamopdf.core import selftest
    assert selftest.run()
    assert "✗" not in capsys.readouterr().out
