import os
import signal
import time

import pymupdf
import pytest
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from euamopdf.ui.window import Cancelled, MainWindow


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app, monkeypatch):
    def unexpected(*a, **k):
        raise AssertionError(f"diálogo inesperado: {a[1:3]}")
    for name in ("warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, unexpected)
    w = MainWindow()
    w.show()
    yield w
    w.document.mark_saved()
    w.close()


def wait(app, cond, timeout=20):
    end = time.time() + timeout
    while not cond():
        assert time.time() < end, "tiempo agotado"
        app.processEvents()
        time.sleep(0.005)


def texts(path):
    with pymupdf.open(path) as d:
        return [p.get_text().strip().rstrip(".") for p in d]


def test_three_pdfs_mixed_and_saved(win, app, make_pdf, tmp_path):
    a, b, c = (make_pdf(n, 2) for n in "abc")
    win.open_files([a, b])
    assert win.path is None and win.document.dirty
    win.insert_files([c], 1)
    win.thumbs.select([5])
    win.thumbs.moved.emit([5], 0)
    win.a_right.trigger()
    out = str(tmp_path / "out.pdf")
    assert win._save_to(out) and not win.isWindowModified()
    assert texts(out) == ["b-pag2", "a-pag1", "c-pag1", "c-pag2", "a-pag2", "b-pag1"]
    win.a_undo.trigger()
    assert win.isWindowModified()


def test_overwrite_original_then_keep_editing(win, make_pdf):
    path = make_pdf("a", 3)
    win.open_files([path])
    win.thumbs.select([0])
    win.a_delete.trigger()
    assert win._save_to(path) and texts(path) == ["a-pag2", "a-pag3"]
    win.a_undo.trigger()  # la página borrada sigue disponible tras pisar el fichero
    assert win._save_to(path) and texts(path) == ["a-pag1", "a-pag2", "a-pag3"]


def test_renders_and_survives_worker_crash(win, app, make_pdf):
    win.open_files([make_pdf("a", 3)])
    r = win._thumb_renderer
    wait(app, lambda: len(r._cache) >= 3)
    os.kill(next(iter(r._worker._pool._processes)), signal.SIGKILL)
    win.thumbs.select([0])
    win.a_right.trigger()
    win.a_right.trigger()
    before = len(r._cache)
    win.thumbs.select([1])
    win.a_left.trigger()
    wait(app, lambda: len(r._cache) > before)


def test_cancel_cleans_up(win, app, make_pdf, tmp_path):
    import _slow
    folder = tmp_path / "destino"
    folder.mkdir()
    QTimer.singleShot(1500, lambda: app.activeModalWidget().findChild(QPushButton).click())
    start = time.time()
    with pytest.raises(Cancelled):
        win._run("Lento", _slow.never_ends, str(folder), folder=str(folder))
    assert time.time() - start < 10 and os.listdir(folder) == []
    win.open_files([make_pdf("a", 1)])  # el siguiente trabajo arranca otro proceso
    assert len(win.document.pages) == 1


def test_open_image_with_marks(win, app, tmp_path):
    from PIL import Image

    from euamopdf.core.marks import HeaderFooter
    path = tmp_path / "foto.png"
    Image.new("RGB", (200, 100), "red").save(path)
    win.open_files([str(path)])
    assert win.path is None and win.isWindowModified() and win.stem == "foto"
    win._change_marks(win.document.set_header, HeaderFooter())
    out = str(tmp_path / "out.pdf")
    assert win._save_to(out) and texts(out) == ["1"]
    wait(app, lambda: {k[0] for k in win._page_renderer._cache} == {"page", "marks"})


def test_drop_position(win, app, make_pdf):
    win.open_files([make_pdf("a", 5)])
    app.processEvents()
    t = win.thumbs
    r = t.visualRect(win.model.index(1))
    assert t.drop_position(r.center() - QPoint(20, 0)) == 1
    assert t.drop_position(r.center() + QPoint(20, 0)) == 2
    assert t.drop_position(QPoint(5, 5000)) == 5


def test_delete_all_and_undo(win, make_pdf):
    win.open_files([make_pdf("a", 2)])
    win.a_all.trigger()
    win.a_delete.trigger()
    assert not win.document.pages and not win.a_save.isEnabled()
    win.a_undo.trigger()
    assert len(win.document.pages) == 2


def test_temp_copies_removed(app, make_pdf):
    w = MainWindow()
    w.open_files([make_pdf("a", 1)])
    folder = w.session._dir.name
    assert os.stat(folder).st_mode & 0o077 == 0
    w.close()
    assert not os.path.exists(folder)


def test_orphan_copies_removed(tmp_path, monkeypatch):
    import subprocess
    import tempfile

    from euamopdf.session import Session
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    dead = subprocess.Popen(["true"])
    dead.wait()
    old, alive = tmp_path / f"euamopdf-{dead.pid}-abc", tmp_path / f"euamopdf-{os.getpid()}-abc"
    for d in (old, alive):
        d.mkdir()
    s = Session()
    assert not old.exists() and alive.exists()
    s.close()
