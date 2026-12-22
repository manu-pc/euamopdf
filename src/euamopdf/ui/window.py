from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (QFileDialog, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QProgressDialog, QSplitter, QStackedWidget, QStyle)

from ..core import engine
from ..core.document import Document, PageRef
from ..session import Session
from ..workers import Worker
from .render import Renderer
from .split_dialog import SplitDialog
from .thumbs import PageModel, ThumbView
from .viewer import Viewer

A4 = (595.0, 842.0)
PDF_FILTER = "PDF (*.pdf *.PDF)"


class MainWindow(QMainWindow):
    _job_done = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.session = Session()
        self.document = Document()
        self.path: str | None = None  # destino de «Guardar»
        self.stem = ""
        self._busy = False
        self._jobs = Worker()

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
        hint = QLabel(self.tr("Arrastra aquí uno o varios PDF\no pulsa Ctrl+O para abrirlos"))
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
        self.a_add = act(t("Añadir PDF…"), self.ask_insert, "Ctrl+Shift+O", "list-add", S.SP_FileDialogNewFolder)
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

        def fill(menu: QMenu, items) -> QMenu:
            for a in items:
                menu.addAction(a) if a else menu.addSeparator()
            return menu

        bar = self.menuBar()
        fill(bar.addMenu(t("&Archivo")), [self.a_open, self.a_add, None, self.a_save, self.a_save_as, None,
                                          self.a_extract, self.a_split, None, self.a_quit])
        fill(bar.addMenu(t("&Editar")), [self.a_undo, self.a_redo, None, self.a_all])
        page_items = [self.a_left, self.a_right, None, self.a_dup, self.a_blank, self.a_delete, None, self.a_extract]
        self._page_menu = fill(bar.addMenu(t("&Páginas")), page_items)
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
        for a in (self.a_open, self.a_add, self.a_save, None, self.a_undo, self.a_redo, None, self.a_left,
                  self.a_right, self.a_delete, None, self.a_split, None, self.a_out, self.a_in):
            tools.addAction(a) if a else tools.addSeparator()

    # --- estado de la ventana -------------------------------------------------
    def _refresh(self, select: list[int] | None = None) -> None:
        self.model.reset(self.document)
        self.viewer.set_pages(self.document.pages)
        self.stack.setCurrentIndex(1 if self.document.pages or self.document.undo_label else 0)
        self.thumbs.select(select or [])
        self._update_actions()
        self._update_status()

    def _update_actions(self) -> None:
        has_pages, has_rows = bool(self.document.pages), bool(self.thumbs.rows())
        for a in (self.a_save, self.a_save_as, self.a_split, self.a_all):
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

    # --- trabajos en segundo plano ----------------------------------------------
    def _run(self, text: str, fn, *args):
        """Ejecuta `fn` en otro proceso manteniendo viva la ventana. Propaga sus errores."""
        self._busy = True
        loop = QEventLoop()
        self._job_done.connect(loop.quit)
        dialog = QProgressDialog(text, "", 0, 0, self)
        dialog.setCancelButton(None)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(2**31 - 1)  # se muestra a mano, solo si tarda
        timer = QTimer(singleShot=True, interval=350)
        timer.timeout.connect(loop.quit)
        try:
            future = self._jobs.submit(fn, *args)
            future.add_done_callback(lambda _: self._job_done.emit())
            timer.start()
            if not future.done():
                loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            timer.stop()
            if not future.done():
                dialog.show()
                while not future.done():
                    loop.exec()
            return future.result()
        finally:
            self._busy = False
            dialog.reset()
            dialog.deleteLater()

    def _try(self, title: str, text: str, fn, *args):
        """Como _run, pero muestra el error y devuelve None."""
        try:
            return self._run(text, fn, *args)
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
        while True:
            try:
                info = self._run(self.tr("Abriendo {}…").format(name), engine.inspect, copy, password)
                return self.session.add(copy, name, password, info)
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
        """Un PDF se abre; varios se combinan en un documento nuevo sin guardar."""
        if not self._confirm_discard():
            return
        opened, refs = self._load_all(paths)
        if not refs:
            return
        self.document = Document(refs)
        self.stem = Path(opened[0]).stem
        self.path = os.path.abspath(opened[0]) if len(opened) == 1 else None
        if not self.path:
            self.document.mark_unsaved()
            self.stem = self.tr("combinado")
        self._refresh([0])

    def insert_files(self, paths: list[str], at: int) -> None:
        _, refs = self._load_all(paths)
        if refs:
            self._edit(self.document.insert, at, refs, self.tr("añadir PDF"))

    def _folder(self) -> str:
        return os.path.dirname(self.path) if self.path else self._last_folder

    _last_folder = os.path.expanduser("~")

    def _ask_paths(self, title: str) -> list[str]:
        paths, _ = QFileDialog.getOpenFileNames(self, title, self._folder(), PDF_FILTER)
        if paths:
            self._last_folder = os.path.dirname(paths[0])
        return paths

    def ask_open(self) -> None:
        paths = self._ask_paths(self.tr("Abrir PDF"))
        if paths:
            self.open_files(paths)

    def ask_insert(self) -> None:
        if not self.document.pages and not self.document.undo_label:
            return self.ask_open()
        paths = self._ask_paths(self.tr("Añadir PDF"))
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

    def _ask_target(self, title: str, name: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(self, title, os.path.join(self._folder(), name), PDF_FILTER)
        if not path:
            return None
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
            if os.path.exists(path) and QMessageBox.question(
                    self, title, self.tr("«{}» ya existe. ¿Sustituirlo?").format(os.path.basename(path))
            ) != QMessageBox.StandardButton.Yes:
                return None
        self._last_folder = os.path.dirname(path)
        return path

    def _write(self, refs, path: str) -> bool:
        if not self._confirm_losses(refs):
            return False
        try:
            self._run(self.tr("Guardando…"), engine.build, list(refs), self.session.sources, path)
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
        if not self._write(self.document.pages, path):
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
            self._write([self.document.pages[r] for r in rows], path)

    def split(self) -> None:
        title, pages = self.tr("Dividir PDF"), list(self.document.pages)
        chapters = self._try(title, self.tr("Leyendo marcadores…"), engine.chapters, pages, self.session.sources)
        if chapters is None:
            return
        dialog = SplitDialog(self.stem, len(pages), chapters, self)
        if not dialog.exec():
            return
        folder = QFileDialog.getExistingDirectory(self, self.tr("Carpeta de destino"), self._folder())
        if not folder or not self._confirm_losses(pages):
            return
        files = self._try(title, self.tr("Dividiendo…"), engine.split, pages, self.session.sources, folder, dialog.parts)
        if files:
            QMessageBox.information(self, title, self.tr("Creados {} ficheros en {}").format(len(files), folder))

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
        event.setAccepted(bool(ThumbView.pdf_paths(event.mimeData())))

    def dropEvent(self, event) -> None:
        paths = ThumbView.pdf_paths(event.mimeData())
        event.acceptProposedAction()
        if self.document.pages:
            self.insert_files(paths, len(self.document.pages))
        else:
            self.open_files(paths)
