from __future__ import annotations

import glob
import os
import shutil
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (QFileDialog, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QProgressDialog, QSplitter, QStackedWidget, QStyle, QToolButton)

from ..core import convert, engine
from ..core.document import Document, PageRef
from ..core.marks import resolve_all
from ..session import Session
from ..workers import Worker
from .dialogs import ChoiceDialog, HeaderDialog, ImagesDialog, WatermarkDialog
from .render import Renderer
from .split_dialog import SplitDialog
from .thumbs import OPENABLE, PageModel, ThumbView
from .viewer import Viewer

A4 = (595.0, 842.0)
PDF_FILTER = "PDF (*.pdf *.PDF)"


def _patterns(exts) -> str:
    return " ".join(f"*{e} *{e.upper()}" for e in exts)


OPEN_FILTER = ";;".join((
    f"Todo lo compatible ({_patterns(OPENABLE)})", PDF_FILTER, f"Imágenes ({_patterns(convert.IMAGES)})",
    f"Documentos ({_patterns(convert.OFFICE)})"))


class Cancelled(Exception):
    pass


class MainWindow(QMainWindow):
    _job_done = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.session = Session()
        self.document = Document()
        self.path: str | None = None  # destino de «Guardar»
        self.stem = ""
        self._busy = False
        self._jobs = Worker(self.session.folder)

        self._thumb_renderer = Renderer(self.session, 60_000_000, self)
        self._page_renderer = Renderer(self.session, 250_000_000, self)
        self.model = PageModel(self.document, self)
        self.thumbs = ThumbView(self._thumb_renderer, self.model)
        self.viewer = Viewer(self._page_renderer)
        split = QSplitter()
        split.addWidget(self.thumbs)
        split.addWidget(self.viewer)
        split.setStretchFactor(1, 1)
        split.setSizes([360, 740])
        hint = QLabel(self.tr("Arrastra aquí PDF, imágenes o documentos\no pulsa Ctrl+O para abrirlos"))
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(hint)
        self.stack.addWidget(split)
        self.setCentralWidget(self.stack)
        self.setAcceptDrops(True)
        self.resize(1100, 760)

        self._page_label, self._zoom_label = QLabel(), QLabel()
        self.statusBar().addPermanentWidget(self._page_label)
        self.statusBar().addPermanentWidget(self._zoom_label)
        self._make_actions()

        self.thumbs.moved.connect(lambda rows, at: self._edit(self.document.move, rows, at))
        self.thumbs.files_dropped.connect(self.insert_files)
        self.thumbs.selectionModel().selectionChanged.connect(self._update_actions)
        self.thumbs.clicked.connect(lambda i: self.viewer.go_to(i.row()))
        self.thumbs.activated.connect(lambda i: self.viewer.go_to(i.row()))
        self.thumbs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.thumbs.customContextMenuRequested.connect(
            lambda pos: self._page_menu.exec(self.thumbs.viewport().mapToGlobal(pos)))
        self.viewer.zoom_changed.connect(lambda _: self._update_status())
        self._current_page = -1
        self.viewer.page_changed.connect(self._set_current)
        self._refresh()

    # --- acciones -----------------------------------------------------------
    def _make_actions(self) -> None:
        S = QStyle.StandardPixmap

        def act(text, slot, key=None, theme="", fallback=None) -> QAction:
            icon = QIcon.fromTheme(theme) if theme else QIcon()
            if icon.isNull() and fallback is not None:
                icon = self.style().standardIcon(fallback)
            a = QAction(icon, text, self)
            a.triggered.connect(lambda _=False: slot())
            if key:
                a.setShortcuts(key if isinstance(key, list) else [QKeySequence(key)])
            return a

        K = QKeySequence.StandardKey
        t = self.tr
        self.a_open = act(t("Abrir…"), self.ask_open, K.Open, "document-open", S.SP_DialogOpenButton)
        self.a_add = act(t("Añadir ficheros…"), self.ask_insert, "Ctrl+Shift+O", "list-add", S.SP_FileDialogNewFolder)
        self.a_save = act(t("Guardar"), self.save, K.Save, "document-save", S.SP_DialogSaveButton)
        self.a_save_as = act(t("Guardar como…"), self.save_as, "Ctrl+Shift+S", "document-save-as")
        self.a_extract = act(t("Extraer selección…"), self.extract, "Ctrl+E")
        self.a_split = act(t("Dividir…"), self.split, None, "edit-cut")
        self.a_quit = act(t("Salir"), self.close, "Ctrl+Q", "application-exit")
        self.a_undo = act(t("Deshacer"), lambda: self._history(self.document.undo), K.Undo, "edit-undo", S.SP_ArrowBack)
        self.a_redo = act(t("Rehacer"), lambda: self._history(self.document.redo),
                          [QKeySequence("Ctrl+Shift+Z"), QKeySequence("Ctrl+Y")], "edit-redo", S.SP_ArrowForward)
        self.a_all = act(t("Seleccionar todo"), self.thumbs.selectAll, K.SelectAll)
        self.a_left = act(t("Girar a la izquierda"), lambda: self._on_rows(self.document.rotate, -90),
                          "Ctrl+Left", "object-rotate-left")
        self.a_right = act(t("Girar a la derecha"), lambda: self._on_rows(self.document.rotate, 90),
                           "Ctrl+Right", "object-rotate-right")
        self.a_delete = act(t("Eliminar"), lambda: self._on_rows(self.document.delete), K.Delete,
                            "edit-delete", S.SP_TrashIcon)
        self.a_dup = act(t("Duplicar"), lambda: self._on_rows(self.document.duplicate), "Ctrl+D")
        self.a_blank = act(t("Insertar página en blanco"), self.insert_blank, "Ctrl+B")
        self.a_in = act(t("Acercar"), lambda: self.viewer.set_zoom(self.viewer.zoom * 1.2),
                        [QKeySequence("Ctrl++"), QKeySequence("Ctrl+=")], "zoom-in")
        self.a_out = act(t("Alejar"), lambda: self.viewer.set_zoom(self.viewer.zoom / 1.2), "Ctrl+-", "zoom-out")
        self.a_real = act(t("Tamaño real"), lambda: self.viewer.set_zoom(1), "Ctrl+0", "zoom-original")
        self.a_fit = act(t("Ajustar al ancho"), self.viewer.fit_width, "Ctrl+1", "zoom-fit-best")

        self.a_header = act(t("Números de página, encabezado y pie…"), self.edit_header, "Ctrl+Shift+N",
                            "format-text-underline", S.SP_FileDialogDetailedView)
        self.a_mark = act(t("Marca de agua…"), self.edit_watermark)
        self.a_images = act(t("Imágenes…"), self.export_images)
        self.a_docx = act(t("Word (.docx)…"), self.export_docx)
        self.a_compress = act(t("PDF comprimido…"), self.export_compressed)

        def fill(menu: QMenu, items) -> QMenu:
            for a in items:
                menu.addAction(a) if a else menu.addSeparator()
            return menu

        bar = self.menuBar()
        self._export_menu = QMenu(t("E&xportar"), self)
        fill(self._export_menu, [self.a_images, self.a_docx, self.a_compress])
        self.a_export = self._export_menu.menuAction()
        icon = QIcon.fromTheme("document-send")
        self.a_export.setIcon(icon if not icon.isNull() else self.style().standardIcon(S.SP_ArrowUp))
        self.a_export.setIconText(t("Exportar"))
        fill(bar.addMenu(t("&Archivo")), [self.a_open, self.a_add, None, self.a_save, self.a_save_as,
                                          self.a_export, None, self.a_extract, self.a_split, None, self.a_quit])
        fill(bar.addMenu(t("&Editar")), [self.a_undo, self.a_redo, None, self.a_all])
        page_items = [self.a_left, self.a_right, None, self.a_dup, self.a_blank, self.a_delete, None, self.a_extract]
        self._page_menu = fill(bar.addMenu(t("&Páginas")), page_items)
        fill(bar.addMenu(t("&Marcas")), [self.a_header, self.a_mark])
        fill(bar.addMenu(t("&Ver")), [self.a_in, self.a_out, self.a_real, self.a_fit])
        tools = self.addToolBar(t("Principal"))
        tools.setMovable(False)
        tools.setIconSize(QSize(20, 20))
        tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.a_open.setIconText(t("Abrir"))
        self.a_add.setIconText(t("Añadir"))
        self.a_left.setIconText(t("Girar izq."))
        self.a_right.setIconText(t("Girar der."))
        self.a_split.setIconText(t("Dividir"))
        self.a_header.setIconText(t("Numerar"))
        for a in (self.a_open, self.a_add, self.a_save, None, self.a_undo, self.a_redo, None, self.a_left,
                  self.a_right, self.a_delete, None, self.a_split, self.a_header, self.a_export, None, self.a_out, self.a_in):
            tools.addAction(a) if a else tools.addSeparator()
        tools.widgetForAction(self.a_export).setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

    # --- estado de la ventana -------------------------------------------------
    def _refresh(self, select: list[int] | None = None) -> None:
        self.model.reset(self.document)
        self.viewer.set_document(self.document)
        self.stack.setCurrentIndex(1 if self.document.pages or self.document.undo_label else 0)
        self.thumbs.select(select or [])
        self._update_actions()
        self._update_status()

    def _update_actions(self) -> None:
        has_pages, has_rows = bool(self.document.pages), bool(self.thumbs.rows())
        for a in (self.a_save, self.a_save_as, self.a_split, self.a_all, self.a_header, self.a_mark,
                  self.a_export, self.a_images, self.a_docx, self.a_compress):
            a.setEnabled(has_pages)
        for a in (self.a_left, self.a_right, self.a_delete, self.a_dup, self.a_extract):
            a.setEnabled(has_rows)
        for a, verb, label in ((self.a_undo, self.tr("Deshacer"), self.document.undo_label),
                               (self.a_redo, self.tr("Rehacer"), self.document.redo_label)):
            a.setEnabled(label is not None)
            a.setText(f"{verb} {label}" if label else verb)
            a.setIconText(verb)
        name = os.path.basename(self.path) if self.path else (self.tr("Sin título") if has_pages else "")
        self.setWindowTitle(f"{name}[*]")
        self.setWindowModified(self.document.dirty)

    def _set_current(self, row: int) -> None:
        self._current_page = row
        self._update_status()

    def _update_status(self) -> None:
        n = len(self.document.pages)
        self._page_label.setText(self.tr("Página {} de {}").format(self._current_page + 1, n) if n else "")
        self._zoom_label.setText(f"{self.viewer.zoom:.0%}" if n else "")

    def _edit(self, operation, *args) -> None:
        self._refresh(operation(*args))

    def _on_rows(self, operation, *args) -> None:
        rows = self.thumbs.rows()
        if rows:
            self._edit(operation, rows, *args)

    def _history(self, step) -> None:
        rows = self.thumbs.rows()
        step()
        self._refresh([r for r in rows if r < len(self.document.pages)])

    def insert_blank(self) -> None:
        rows = self.thumbs.rows()
        at = rows[-1] + 1 if rows else len(self.document.pages)
        near = self.document.pages[at - 1].view_size if at else A4
        self._edit(self.document.insert, at, [PageRef(None, 0, near)], self.tr("insertar página en blanco"))

    def edit_header(self) -> None:
        dialog = HeaderDialog(self.document.marks.header, self)
        if dialog.exec():
            self._change_marks(self.document.set_header, dialog.value())

    def edit_watermark(self) -> None:
        dialog = WatermarkDialog(self.document.marks.watermark, self)
        if dialog.exec():
            self._change_marks(self.document.set_watermark, dialog.value())

    def _change_marks(self, setter, value) -> None:
        """Las páginas no cambian: se conservan la selección y la posición."""
        setter(value)
        self._update_actions()
        self.thumbs.viewport().update()
        self.viewer.viewport().update()

    # --- trabajos en segundo plano ----------------------------------------------
    def _run(self, text: str, fn, *args, folder: str = ""):
        """Ejecuta `fn` en otro proceso manteniendo viva la ventana. Propaga sus errores.

        `folder` es la carpeta de destino: si la tarea se cancela o el proceso cae,
        se borran los temporales que hubiera dejado allí."""
        self._busy = True
        loop = QEventLoop()
        self._job_done.connect(loop.quit)
        dialog = QProgressDialog(text, self.tr("Cancelar"), 0, 0, self)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setAutoReset(False)
        dialog.setAutoClose(False)
        dialog.setMinimumDuration(2**31 - 1)  # se muestra a mano, solo si tarda
        dialog.reset()
        cancelled = False
        pids: list[int] = []

        def cancel() -> None:
            nonlocal cancelled
            cancelled = True
            self._jobs.kill()

        def tick() -> None:
            done, total = self._jobs.progress()
            if total:
                dialog.setMaximum(total)
                dialog.setValue(min(done, total))
        wait = QTimer(singleShot=True, interval=350)
        wait.timeout.connect(loop.quit)
        poll = QTimer(interval=150)
        poll.timeout.connect(tick)
        try:
            future = self._jobs.submit(fn, *args)
            pids = self._jobs.pids()
            future.add_done_callback(lambda _: self._job_done.emit())
            wait.start()
            if not future.done():
                loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            wait.stop()
            if not future.done():
                dialog.canceled.connect(cancel)
                dialog.show()
                poll.start()
                while not future.done():
                    loop.exec()
            return future.result()
        except BrokenProcessPool:
            if folder:
                for pid in pids:
                    for path in glob.glob(os.path.join(glob.escape(folder), engine.tmp_prefix(pid) + "*")):
                        shutil.rmtree(path) if os.path.isdir(path) else os.unlink(path)
            if cancelled:
                raise Cancelled from None
            raise engine.PdfError(self.tr("El motor PDF se ha cerrado inesperadamente; "
                                          "puede que el fichero esté dañado.")) from None
        finally:
            self._busy = False
            poll.stop()
            dialog.blockSignals(True)
            dialog.close()
            dialog.deleteLater()

    def _try(self, title: str, text: str, fn, *args, folder: str = ""):
        """Como _run, pero muestra el error y devuelve None. Cancelar no es un error."""
        try:
            return self._run(text, fn, *args, folder=folder)
        except Cancelled:
            self.statusBar().showMessage(self.tr("Cancelado"), 4000)
        except engine.PdfError as e:
            QMessageBox.warning(self, title, str(e))
        except Exception as e:
            QMessageBox.critical(self, title, self.tr("Error inesperado del motor PDF: {}").format(e or type(e).__name__))
        return None

    # --- abrir ------------------------------------------------------------------
    def _load(self, path: str) -> list[PageRef] | None:
        name, password = os.path.basename(path), ""
        title = self.tr("No se puede abrir «{}»").format(name)
        try:
            copy = self.session.copy(path)
        except OSError as e:
            QMessageBox.warning(self, title, e.strerror or str(e))
            return None
        ext = Path(name).suffix.lower()
        if ext in convert.IMAGES + convert.OFFICE:
            pdf = str(Path(copy).with_suffix(".pdf"))
            fn = convert.image_to_pdf if ext in convert.IMAGES else convert.office_to_pdf
            done = self._try(title, self.tr("Convirtiendo {}…").format(name), fn, copy, pdf)
            os.unlink(copy)
            if done is None:
                return None
            copy = pdf
        while True:
            try:
                info = self._run(self.tr("Abriendo {}…").format(name), engine.inspect, copy, password)
                return self.session.add(copy, name, password, info)
            except Cancelled:
                pass
            except engine.PasswordNeeded as e:
                password, ok = QInputDialog.getText(self, name, f"{e}\n" + self.tr("Contraseña:"),
                                                    QLineEdit.EchoMode.Password)
                if ok:
                    continue
            except engine.PdfError as e:
                QMessageBox.warning(self, title, str(e))
            except Exception as e:
                QMessageBox.critical(self, title, self.tr("Error inesperado del motor PDF: {}").format(e or type(e).__name__))
            os.unlink(copy)
            return None

    def _load_all(self, paths: list[str]) -> tuple[list[str], list[PageRef]]:
        opened, refs = [], []
        for path in paths:
            pages = self._load(path)
            if pages:
                opened.append(path)
                refs += pages
        return opened, refs

    def open_files(self, paths: list[str]) -> None:
        """Un PDF se abre; varios ficheros, o de otro tipo, dan un documento nuevo sin guardar."""
        if not self._confirm_discard():
            return
        opened, refs = self._load_all(paths)
        if not refs:
            return
        self.document = Document(refs)
        self.stem = Path(opened[0]).stem
        self.path = None
        if len(opened) == 1 and opened[0].lower().endswith(".pdf"):
            self.path = os.path.abspath(opened[0])
        else:
            self.document.mark_unsaved()
            self._last_folder = os.path.dirname(os.path.abspath(opened[0]))
        if len(opened) > 1:
            self.stem = self.tr("combinado")
        self._refresh([0])

    def insert_files(self, paths: list[str], at: int) -> None:
        _, refs = self._load_all(paths)
        if refs:
            self._edit(self.document.insert, at, refs, self.tr("añadir ficheros"))

    def _folder(self) -> str:
        return os.path.dirname(self.path) if self.path else self._last_folder

    _last_folder = os.path.expanduser("~")

    def _ask_paths(self, title: str) -> list[str]:
        paths, _ = QFileDialog.getOpenFileNames(self, title, self._folder(), OPEN_FILTER)
        if paths:
            self._last_folder = os.path.dirname(paths[0])
        return paths

    def ask_open(self) -> None:
        paths = self._ask_paths(self.tr("Abrir"))
        if paths:
            self.open_files(paths)

    def ask_insert(self) -> None:
        if not self.document.pages and not self.document.undo_label:
            return self.ask_open()
        paths = self._ask_paths(self.tr("Añadir ficheros"))
        rows = self.thumbs.rows()
        if paths:
            self.insert_files(paths, rows[-1] + 1 if rows else len(self.document.pages))

    # --- guardar -----------------------------------------------------------------
    def _loses(self, refs) -> str:
        """Avisa de lo que el fichero nuevo no va a conservar."""
        infos = [self.session.infos[s] for s in {r.source for r in refs} if s is not None]
        notes = []
        if any(i.encrypted for i in infos):
            notes.append(self.tr("El PDF original está protegido y la copia se guardará sin contraseña ni restricciones."))
        untouched = not self.document.undo_label and len(infos) == 1 and len(refs) == len(infos[0].sizes)
        if any(i.signed for i in infos) and not untouched:
            notes.append(self.tr("El PDF original tiene firmas digitales, que dejarán de ser válidas."))
        return "\n\n".join(notes)

    def _confirm_losses(self, refs) -> bool:
        text = self._loses(refs)
        return not text or QMessageBox.warning(
            self, self.tr("Antes de guardar"), text + "\n\n" + self.tr("¿Continuar?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes

    def _ask_target(self, title: str, name: str, ext: str = ".pdf") -> str | None:
        path, _ = QFileDialog.getSaveFileName(self, title, os.path.join(self._folder(), name),
                                              PDF_FILTER if ext == ".pdf" else f"*{ext}")
        if not path:
            return None
        if not path.lower().endswith(ext):
            path += ext
            if os.path.exists(path) and QMessageBox.question(
                    self, title, self.tr("«{}» ya existe. ¿Sustituirlo?").format(os.path.basename(path))
            ) != QMessageBox.StandardButton.Yes:
                return None
        self._last_folder = os.path.dirname(path)
        return path

    def _content(self, rows: list[int] | None = None):
        """(páginas, marcas) de las filas dadas, o de todas."""
        pages, marks = self.document.pages, resolve_all(self.document.marks, len(self.document.pages))
        rows = range(len(pages)) if rows is None else rows
        return [pages[r] for r in rows], [marks[r] for r in rows]

    def _write(self, path: str, rows: list[int] | None = None) -> bool:
        refs, marks = self._content(rows)
        if not self._confirm_losses(refs):
            return False
        try:
            self._run(self.tr("Guardando…"), engine.build, refs, self.session.sources, path, marks,
                      folder=os.path.dirname(os.path.realpath(path)))
        except Cancelled:
            return False
        except Exception as e:
            QMessageBox.critical(self, self.tr("No se ha guardado"), str(e) or type(e).__name__)
            return False
        self.statusBar().showMessage(self.tr("Guardado en {}").format(path), 6000)
        return True

    _overwrite_ok: str | None = None  # destino que el usuario ya aceptó sobrescribir

    def save(self) -> bool:
        """La primera vez pregunta antes de pisar el original."""
        if not self.document.pages:
            return False
        if self.path and not self.document.dirty:
            return True
        if not self.path:
            return self.save_as()
        if self._overwrite_ok != self.path:
            box = QMessageBox(QMessageBox.Icon.Question, self.tr("Guardar"),
                              self.tr("¿Sustituir «{}» o guardar una copia?").format(os.path.basename(self.path)),
                              parent=self)
            copy = box.addButton(self.tr("Guardar copia…"), QMessageBox.ButtonRole.AcceptRole)
            replace = box.addButton(self.tr("Sustituir"), QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(copy)
            box.exec()
            if box.clickedButton() is copy:
                return self.save_as()
            if box.clickedButton() is not replace:
                return False
        return self._save_to(self.path)

    def save_as(self) -> bool:
        if not self.document.pages:
            return False
        suffix = self.tr(" (editado)") if self.path and self._overwrite_ok != self.path else ""
        path = self._ask_target(self.tr("Guardar como"), f"{self.stem}{suffix}.pdf")
        return bool(path) and self._save_to(path)

    def _save_to(self, path: str) -> bool:
        if not self._write(path):
            return False
        self.path = self._overwrite_ok = path
        self.stem = Path(path).stem
        self.document.mark_saved()
        self._update_actions()
        return True

    def extract(self) -> None:
        rows = self.thumbs.rows()
        path = rows and self._ask_target(self.tr("Extraer páginas"), self.tr("{} (extracto).pdf").format(self.stem))
        if path:
            self._write(path, rows)

    def split(self) -> None:
        title = self.tr("Dividir PDF")
        pages, marks = self._content()
        chapters = self._try(title, self.tr("Leyendo marcadores…"), engine.chapters, pages, self.session.sources)
        if chapters is None:
            return
        dialog = SplitDialog(self.stem, len(pages), chapters, self)
        if not dialog.exec():
            return
        folder = QFileDialog.getExistingDirectory(self, self.tr("Carpeta de destino"), self._folder())
        if not folder or not self._confirm_losses(pages):
            return
        files = self._try(title, self.tr("Dividiendo…"), engine.split, pages, self.session.sources, folder,
                          dialog.parts, marks, folder=folder)
        if files:
            QMessageBox.information(self, title, self.tr("Creados {} ficheros en {}").format(len(files), folder))

    # --- exportar --------------------------------------------------------------------
    def export_images(self) -> None:
        title = self.tr("Exportar como imágenes")
        count = len(self.document.pages)
        dialog = ImagesDialog(count, self.thumbs.rows(), self)
        if not dialog.exec():
            return
        folder = QFileDialog.getExistingDirectory(self, self.tr("Carpeta de destino"), self._folder())
        if not folder:
            return
        refs, marks = self._content(dialog.rows)
        names = [f"{self.stem} {r + 1:0{len(str(count))}}" for r in dialog.rows]
        files = self._try(title, self.tr("Exportando imágenes…"), convert.to_images, refs, self.session.sources,
                          folder, marks, names, dialog.fmt.currentData(), dialog.dpi.value(), folder=folder)
        if files:
            QMessageBox.information(self, title, self.tr("Creados {} ficheros en {}").format(len(files), folder))

    def _export_file(self, title: str, name: str, ext: str, text: str, fn, option):
        path = self._ask_target(title, name, ext)
        if not path:
            return None, None
        refs, marks = self._content()
        return path, self._try(title, text, fn, refs, self.session.sources, path, marks, option,
                               folder=os.path.dirname(os.path.realpath(path)))

    def export_docx(self) -> None:
        title = self.tr("Exportar a Word")
        dialog = ChoiceDialog(title, [
            (True, self.tr("Editable: texto, tablas e imágenes. El aspecto puede variar.")),
            (False, self.tr("Idéntico: cada página es una imagen. No se puede editar el texto."))], 0, self)
        if not dialog.exec():
            return
        path, result = self._export_file(title, f"{self.stem}.docx", ".docx", self.tr("Convirtiendo a Word…"),
                                         convert.to_docx, dialog.value())
        if result is None:
            return
        notes = [self.tr("Guardado en {}").format(path)]
        if result["imagen"]:
            notes.append(self.tr("Páginas que no se han podido convertir y van como imagen: {}").format(
                ", ".join(map(str, result["imagen"]))))
        if result["sin_texto"]:
            notes.append(self.tr("Páginas sin texto reconocible (¿escaneadas?): {}").format(
                ", ".join(map(str, result["sin_texto"]))))
        if result["incompletas"]:
            notes.append(self.tr("Páginas a las que les puede faltar texto; revísalas: {}").format(
                ", ".join(map(str, result["incompletas"]))))
        QMessageBox.information(self, title, "\n\n".join(notes))

    def export_compressed(self) -> None:
        title = self.tr("Exportar PDF comprimido")
        dialog = ChoiceDialog(title, [
            ("alta", self.tr("Calidad alta: imágenes a 200 ppp")),
            ("media", self.tr("Calidad media: imágenes a 150 ppp")),
            ("baja", self.tr("Tamaño mínimo: imágenes a 100 ppp"))], 1, self)
        if not dialog.exec() or not self._confirm_losses(self.document.pages):
            return
        path, result = self._export_file(title, self.tr("{} (comprimido).pdf").format(self.stem), ".pdf",
                                         self.tr("Comprimiendo…"), convert.compress, dialog.value())
        if result is None:
            return
        before, after = result
        size = self.locale().formattedDataSize
        text = (self.tr("De {} a {} ({:.0%} menos).").format(size(before), size(after), 1 - after / before)
                if after < before else self.tr("Este PDF ya no se puede reducir más: se ha guardado igual."))
        QMessageBox.information(self, title, text)

    # --- cierre y arrastre sobre la ventana -------------------------------------------
    def _confirm_discard(self) -> bool:
        if not self.document.dirty:
            return True
        B = QMessageBox.StandardButton
        answer = QMessageBox.question(self, self.tr("Cambios sin guardar"), self.tr("¿Guardar los cambios?"),
                                      B.Save | B.Discard | B.Cancel, B.Save)
        return self.save() if answer == B.Save else answer == B.Discard

    def closeEvent(self, event) -> None:
        if self._busy or not self._confirm_discard():
            event.ignore()
            return
        for part in (self._thumb_renderer, self._page_renderer, self._jobs, self.session):
            part.close()
        event.accept()

    def dragEnterEvent(self, event) -> None:
        event.setAccepted(bool(ThumbView.file_paths(event.mimeData())))

    def dropEvent(self, event) -> None:
        paths = ThumbView.file_paths(event.mimeData())
        event.acceptProposedAction()
        if self.document.pages:
            self.insert_files(paths, len(self.document.pages))
        else:
            self.open_files(paths)
