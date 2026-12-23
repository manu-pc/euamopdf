from __future__ import annotations

import glob
import os
import shutil
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QIcon, QImage, QKeySequence
from PySide6.QtWidgets import (QDialog, QDockWidget, QDoubleSpinBox, QFileDialog, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QProgressDialog, QSplitter, QStackedWidget, QStyle, QTextBrowser, QToolButton, QVBoxLayout, QWidget)

from .. import __version__
from ..core import batch, compare, convert, engine, ocr, search, sign
from ..core.document import Content, Document, PageRef
from ..core.edits import Bookmark, Edit, Protection
from ..session import Session
from ..workers import Worker
from .bookmarks import BookmarkPanel
from .dialogs import ChoiceDialog, ColorButton, HeaderDialog, ImagesDialog, ProtectDialog, WatermarkDialog, clean_uri
from .editing import SELECT
from . import printing
from .find import FindBar
from .render import Renderer
from .signature import SignatureDialog
from .split_dialog import SplitDialog
from .tools import BatchDialog, CompareWindow, OcrDialog, SignDialog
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
        self.find = FindBar()
        right = QWidget()
        column = QVBoxLayout(right)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.find)
        column.addWidget(self.viewer)
        split.addWidget(right)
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
        self._make_tools()
        self._make_bookmarks()

        self.thumbs.moved.connect(lambda rows, at: self._edit(self.document.move, rows, at))
        self.thumbs.files_dropped.connect(self.insert_files)
        self.thumbs.selectionModel().selectionChanged.connect(self._update_actions)
        self.thumbs.clicked.connect(lambda i: self.viewer.go_to(i.row()))
        self.thumbs.activated.connect(lambda i: self.viewer.go_to(i.row()))
        self.thumbs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.thumbs.customContextMenuRequested.connect(
            lambda pos: self._page_menu.exec(self.thumbs.viewport().mapToGlobal(pos)))
        self.viewer.zoom_changed.connect(lambda _: self._update_status())
        self.find.search.connect(self._search)
        self.find.show_match.connect(self.viewer.show_found)
        self.find.redact_all.connect(self._redact_found)
        self.find.closed.connect(self._end_search)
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
        self.a_print = act(t("Imprimir…"), self.print_, K.Print, "document-print")
        self.a_find = act(t("Buscar…"), lambda: self.find.start(self.viewer.editor.selected_text()), K.Find, "edit-find")
        self.a_next = act(t("Buscar siguiente"), lambda: self.find.step(1), "F3")
        self.a_previous = act(t("Buscar anterior"), lambda: self.find.step(-1), "Shift+F3")
        self.a_help = act(t("Manual"), self.show_manual, "F1", "help-contents")
        self.a_about = act(t("Acerca de euamopdf"), self.about, None, "help-about")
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
        # Suprimir solo borra páginas con el foco en las miniaturas; en el visor, anotaciones.
        self.a_delete.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.thumbs.addAction(self.a_delete)
        self.a_copy = act(t("Copiar texto"), self.viewer.editor.copy, K.Copy, "edit-copy")
        self.a_protect = act(t("Proteger con contraseña…"), self.protect, None, "dialog-password")
        self.a_clean = QAction(t("Quitar metadatos al guardar"), self, checkable=True)
        self.a_clean.setToolTip(t("Título, autor, programas y fechas"))
        self.a_clean.triggered.connect(lambda on: self._change_marks(self.document.set_clean, on))
        self.a_flat = act(t("PDF aplanado…"), self.export_flat)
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
        self.a_pdfa = act(t("PDF/A para archivar…"), self.export_pdfa)
        self.a_ocr = act(t("Reconocer texto (OCR)…"), self.recognise, "Ctrl+Shift+R")
        self.a_sign = act(t("Firmar con certificado…"), self.sign)
        self.a_verify = act(t("Comprobar firmas digitales"), self.verify)
        self.a_compare = act(t("Comparar con otro documento…"), self.compare)
        self.a_batch = act(t("Procesar por lotes…"), self.batch)
        self.a_compress = act(t("PDF comprimido…"), self.export_compressed)

        def fill(menu: QMenu, items) -> QMenu:
            for a in items:
                menu.addAction(a) if a else menu.addSeparator()
            return menu

        bar = self.menuBar()
        self._export_menu = QMenu(t("E&xportar"), self)
        fill(self._export_menu, [self.a_images, self.a_docx, self.a_compress, self.a_flat, self.a_pdfa])
        self.a_export = self._export_menu.menuAction()
        icon = QIcon.fromTheme("document-send")
        self.a_export.setIcon(icon if not icon.isNull() else self.style().standardIcon(S.SP_ArrowUp))
        self.a_export.setIconText(t("Exportar"))
        fill(bar.addMenu(t("&Archivo")), [self.a_open, self.a_add, None, self.a_save, self.a_save_as,
                                          self.a_export, self.a_protect, self.a_clean, None, self.a_print, None, self.a_extract, self.a_split, None, self.a_quit])
        fill(bar.addMenu(t("&Editar")), [self.a_undo, self.a_redo, None, self.a_copy, self.a_all, None,
                                         self.a_find, self.a_next, self.a_previous])
        page_items = [self.a_left, self.a_right, None, self.a_dup, self.a_blank, self.a_delete, None, self.a_extract]
        self._annotate_menu = QMenu(t("A&notar"), self)
        self._page_menu = fill(bar.addMenu(t("&Páginas")), page_items)
        bar.addMenu(self._annotate_menu)
        fill(bar.addMenu(t("&Marcas")), [self.a_header, self.a_mark])
        fill(bar.addMenu(t("&Herramientas")), [self.a_ocr, None, self.a_sign, self.a_verify, None, self.a_compare, self.a_batch])
        self._view_menu = fill(bar.addMenu(t("&Ver")), [self.a_in, self.a_out, self.a_real, self.a_fit])
        fill(bar.addMenu(t("A&yuda")), [self.a_help, self.a_about])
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

    def _make_tools(self) -> None:
        """Barra de anotaciones: herramientas excluyentes, color y tamaño del texto."""
        editor, t = self.viewer.editor, self.tr
        self.addToolBarBreak()
        bar = self.addToolBar(t("Anotar"))
        bar.setMovable(False)
        self._tools = {}
        group = QActionGroup(self)
        for item in ((SELECT, t("Seleccionar"), ""), ("highlight", t("Resaltar"), "Ctrl+H"),
                                ("underline", t("Subrayar"), "Ctrl+U"), ("strikeout", t("Tachar"), ""),
                                ("note", t("Nota"), ""), ("text", t("Escribir"), "Ctrl+T"),
                                ("ink", t("Dibujar"), ""), ("image", t("Firma"), ""), None,
                                ("edit", t("Modificar"), "Ctrl+M"), ("link", t("Enlace"), "Ctrl+K"),
                                ("redact", t("Censurar"), ""), ("field", t("Campo"), "")):
            if item is None:
                bar.addSeparator()
                self._annotate_menu.addSeparator()
                continue
            tool, text, key = item
            a = QAction(text, self, checkable=True, checked=tool == SELECT)
            if key:
                a.setShortcut(QKeySequence(key))
            a.triggered.connect(lambda _=False, tool=tool: self.use_tool(tool))
            group.addAction(a)
            bar.addAction(a)
            self._annotate_menu.addAction(a)
            self._tools[tool] = a
        bar.addSeparator()
        self._color = ColorButton("#000000")
        self._color.setToolTip(t("Color"))
        self._color.picked.connect(editor.recolor)
        self._size = QDoubleSpinBox(minimum=4, maximum=144, value=editor.text_size, decimals=1, suffix=" pt")
        self._size.setToolTip(t("Tamaño del texto"))
        self._size.valueChanged.connect(editor.resize_text)
        bar.addWidget(self._color)
        bar.addWidget(self._size)
        editor.tool_finished.connect(lambda: self._tools[SELECT].trigger())
        editor.changed.connect(self._content_changed)
        editor.selection_changed.connect(self._sync_tools)
        editor.text_changed.connect(self._check_fonts)
        editor.follow.connect(self._follow_link)
        editor.image_action.connect(self._image_action)
        self._tools["edit"].setToolTip(t("Cambiar el texto y las imágenes que ya tiene el PDF"))
        self._tools["field"].setToolTip(t("Crear un campo de formulario: arrastra para dibujarlo"))
        self._tools["redact"].setToolTip(t("Eliminar de verdad lo que haya debajo, al guardar"))

    def _check_fonts(self, row: int, edit) -> None:
        """Avisa si el texto nuevo no se puede escribir con la fuente original."""
        ref = self.document.pages[row]
        fonts = self._try(self.tr("Cambiar texto"), self.tr("Comprobando la fuente…"), engine.substitutes,
                          self.session.sources[ref.source], ref.index, edit)
        if fonts is None:
            self._history(self.document.undo)
        elif fonts:
            self.statusBar().showMessage(self.tr("A la fuente original le faltan letras: se usa {}, parecida")
                                         .format(" y ".join(fonts)), 10000)

    def _follow_link(self, uri: str, page: int) -> None:
        if page >= 0:
            self.viewer.go_to(page)
        elif not clean_uri(uri):
            QMessageBox.warning(self, self.tr("Enlace"), self.tr("Por seguridad no se abre esta dirección:\n{}").format(uri))
        elif QMessageBox.question(self, self.tr("Enlace"), self.tr("¿Abrir esta dirección en el navegador?\n{}")
                                  .format(uri)) == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl(uri))

    def _image_action(self, action: str) -> None:
        editor = self.viewer.editor
        edit = editor.selected_edit()
        if not edit:
            return
        if action == "save":
            ref = self.document.pages[editor.selected[0]]
            path = self._ask_target(self.tr("Guardar imagen"), self.tr("{} (imagen).png").format(self.stem), ".png")
            if path:
                self._try(self.tr("Guardar imagen"), self.tr("Guardando…"), engine.save_image,
                          self.session.sources[ref.source], ref.index, edit.origin, path,
                          folder=os.path.dirname(os.path.realpath(path)))
            return
        selected, virtual = editor.selected, editor.virtual
        path, _ = QFileDialog.getOpenFileName(self, self.tr("Sustituir imagen"), self._folder(),
                                              f"Imágenes ({_patterns(convert.IMAGES)})")
        if not path:
            return
        image = QImage(path)
        if image.isNull():
            QMessageBox.warning(self, self.tr("Sustituir imagen"), self.tr("No se puede leer la imagen."))
            return
        copy = self.session.new_path(".png")
        image.save(copy)
        editor.selected, editor.virtual = selected, virtual
        editor.replace_image(copy, image.width() / image.height())

    # --- marcadores ----------------------------------------------------------------
    def _make_bookmarks(self) -> None:
        self.bookmarks = BookmarkPanel()
        self._dock = QDockWidget(self.tr("Marcadores"), self)
        self._dock.setWidget(self.bookmarks)
        self._dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self._dock)
        self._dock.hide()
        self._shown_bookmarks = None
        action = self._dock.toggleViewAction()
        action.setShortcut(QKeySequence("F9"))
        self._view_menu.addSeparator()
        self._view_menu.addAction(action)
        action.triggered.connect(lambda: self._load_bookmarks())
        self.bookmarks.edited.connect(self._bookmarks_edited)
        self.bookmarks.activated.connect(self._go_to_key)
        self.bookmarks.add_requested.connect(self.add_bookmark)

    def _current_bookmarks(self) -> list:
        """Los propios del documento o, si no se han tocado, los de los PDF de origen."""
        if self.document.bookmarks is not None:
            here = {(r.source, r.index) for r in self.document.pages}
            return [b for b in self.document.bookmarks if b.page in here]
        if not self.document.pages:
            return []
        return self._try(self.tr("Marcadores"), self.tr("Leyendo marcadores…"), engine.outline,
                         self.document.pages, self.session.sources) or []

    def _load_bookmarks(self) -> None:
        if not self._dock.isVisible():
            return
        state = self.document.bookmarks, tuple((r.source, r.index) for r in self.document.pages)
        if state != self._shown_bookmarks:
            self._shown_bookmarks = state
            self.bookmarks.show_bookmarks(self._current_bookmarks())

    def _bookmarks_edited(self, items: list) -> None:
        self.document.set_bookmarks(items)
        self._shown_bookmarks = self.document.bookmarks, tuple((r.source, r.index) for r in self.document.pages)
        self._update_actions()

    def _go_to_key(self, key) -> None:
        row = self.viewer.editor._row_of(tuple(key))
        if row >= 0:
            self.viewer.go_to(row)

    def add_bookmark(self) -> None:
        if self._current_page < 0:
            return
        title, ok = QInputDialog.getText(self, self.tr("Marcador"), self.tr("Título:"), QLineEdit.EchoMode.Normal,
                                         self.tr("Página {}").format(self._current_page + 1))
        if not ok or not title.strip():
            return
        items = self._current_bookmarks()
        order = {}
        for n, r in enumerate(self.document.pages):
            order.setdefault((r.source, r.index), n)
        ref = self.document.pages[self._current_page]
        # Detrás del último marcador que apunte a esta página o a una anterior, a su mismo nivel.
        at = max((n + 1 for n, b in enumerate(items) if order[b.page] <= self._current_page), default=0)
        items.insert(at, Bookmark(items[at - 1].level if at else 1, title.strip(), (ref.source, ref.index)))
        self._bookmarks_edited(items)
        self.bookmarks.show_bookmarks(items)

    def use_tool(self, tool: str) -> None:
        if tool == "image":
            dialog = SignatureDialog(self._folder(), self)
            if not dialog.exec():
                self._tools[SELECT].trigger()
                return
            path = self.session.new_path(".png")
            dialog.image.save(path)
            self.viewer.editor.image = path, dialog.image.width() / dialog.image.height()
            self.statusBar().showMessage(self.tr("Haz clic donde quieras colocar la firma"), 6000)
        self.viewer.editor.set_tool(tool)
        self._sync_tools()

    def _sync_tools(self) -> None:
        editor = self.viewer.editor
        color, edit = editor.current_color(), editor.selected_edit()
        self._color.setEnabled(color is not None)
        if color:
            self._color.show_color(color)
        text = edit.kind == "text" if edit else editor.tool == "text"
        self._size.setEnabled(text)
        if edit and text:
            self._size.blockSignals(True)
            self._size.setValue(edit.size)
            self._size.blockSignals(False)

    # --- estado de la ventana -------------------------------------------------
    def _refresh(self, select: list[int] | None = None) -> None:
        self._forget_search()
        self.viewer.editor.clear()
        self.model.reset(self.document)
        self.viewer.set_document(self.document)
        self.stack.setCurrentIndex(1 if self.document.pages or self.document.undo_label else 0)
        self.thumbs.select(select or [])
        self._update_actions()
        self._update_status()
        self._load_bookmarks()

    def _update_actions(self) -> None:
        has_pages, has_rows = bool(self.document.pages), bool(self.thumbs.rows())
        for a in (self.a_save, self.a_save_as, self.a_split, self.a_all, self.a_header, self.a_mark,
                  self.a_export, self.a_images, self.a_docx, self.a_compress, self.a_flat, self.a_protect, self.a_clean,
                  self.a_pdfa, self.a_ocr, self.a_sign, self.a_verify, self.a_compare,
                  self.a_print, self.a_find, self.a_next, self.a_previous):
            a.setEnabled(has_pages)
        for a in (self.a_left, self.a_right, self.a_delete, self.a_dup, self.a_extract):
            a.setEnabled(has_rows)
        for a, verb, label in ((self.a_undo, self.tr("Deshacer"), self.document.undo_label),
                               (self.a_redo, self.tr("Rehacer"), self.document.redo_label)):
            a.setEnabled(label is not None)
            a.setText(f"{verb} {label}" if label else verb)
            a.setIconText(verb)
        self.a_clean.setChecked(self.document.clean)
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
        self.viewer.editor.finish()
        self._refresh(operation(*args))

    def _on_rows(self, operation, *args) -> None:
        rows = self.thumbs.rows()
        if rows:
            self._edit(operation, rows, *args)

    def _history(self, step) -> None:
        self.viewer.editor.finish()
        rows, pages = self.thumbs.rows(), self.document.pages
        step()
        now = self.document.pages
        if [(p.source, p.index, p.rotation) for p in pages] == [(p.source, p.index, p.rotation) for p in now]:
            self.viewer.editor.clear()
            self._content_changed()
            return
        self._refresh([r for r in rows if r < len(self.document.pages)])

    _blanks = 0

    def insert_blank(self) -> None:
        rows = self.thumbs.rows()
        at = rows[-1] + 1 if rows else len(self.document.pages)
        near = self.document.pages[at - 1].view_size if at else A4
        self._blanks += 1
        self._edit(self.document.insert, at, [PageRef(None, self._blanks, near)], self.tr("insertar página en blanco"))

    def edit_header(self) -> None:
        dialog = HeaderDialog(self.document.marks.header, self)
        if dialog.exec():
            self._change_marks(self.document.set_header, dialog.value())

    def edit_watermark(self) -> None:
        dialog = WatermarkDialog(self.document.marks.watermark, self)
        if dialog.exec():
            self._change_marks(self.document.set_watermark, dialog.value())

    def _change_marks(self, setter, value) -> None:
        setter(value)
        self._content_changed()

    def _content_changed(self) -> None:
        """Las páginas son las mismas: se conservan la selección y la posición."""
        self._forget_search()
        self._load_bookmarks()
        self._update_actions()
        self.thumbs.viewport().update()
        self.viewer.refresh()

    def protect(self) -> None:
        dialog = ProtectDialog(self.document.protection, self)
        if dialog.exec():
            self._change_marks(self.document.set_protection, dialog.value())
            self.statusBar().showMessage(self.tr("Se aplicará al guardar") if dialog.value()
                                         else self.tr("Sin contraseña"), 5000)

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
        # Un PDF que pedía contraseña la conserva al guardarlo, salvo que se quite.
        password = self.session.sources[refs[0].source].password if len(opened) == 1 else ""
        self.document = Document(refs, Protection(password) if password else None)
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
        if not refs:
            return
        changes = {}
        if self.document.bookmarks is not None:  # ya son propios: se les suman los de lo añadido
            extra = self._try(self.tr("Marcadores"), self.tr("Leyendo marcadores…"), engine.outline, refs,
                              self.session.sources)
            changes["bookmarks"] = (*self.document.bookmarks, *(extra or ()))
        self._refresh(self.document.insert(at, refs, self.tr("añadir ficheros"), **changes))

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
        if any(i.encrypted for i in infos) and not self.document.protection:
            notes.append(self.tr("El PDF original está protegido y se guardará sin contraseña ni restricciones."))
        untouched = not self.document.undo_label and len(infos) == 1 and len(refs) == len(infos[0].sizes)
        if any(i.signed for i in infos) and not untouched:
            notes.append(self.tr("El PDF original tiene firmas digitales, que dejarán de ser válidas."))
        if any(e.kind == "redact" for r in refs for e in r.edits):
            notes.append(self.tr("Lo censurado se eliminará del fichero guardado y no se podrá recuperar de él. "
                                 "Revisa aparte los marcadores, los adjuntos y los metadatos."))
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

    def _content(self, rows: list[int] | None = None) -> Content:
        """Lo que hay que escribir, incluido lo que se esté tecleando ahora mismo."""
        self.viewer.editor.finish()
        content = self.document.content(self.session.sources)
        return content if rows is None else content.subset(rows)

    def _write(self, path: str, rows: list[int] | None = None) -> bool:
        content = self._content(rows)
        if not self._confirm_losses(content.pages):
            return False
        try:
            self._run(self.tr("Guardando…"), engine.build, content, path,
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
        self.viewer.editor.finish()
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
        content = self._content()
        pages = content.pages
        chapters = self._try(title, self.tr("Leyendo marcadores…"), engine.chapters, content)
        if chapters is None:
            return
        dialog = SplitDialog(self.stem, len(pages), chapters, self)
        if not dialog.exec():
            return
        folder = QFileDialog.getExistingDirectory(self, self.tr("Carpeta de destino"), self._folder())
        if not folder or not self._confirm_losses(pages):
            return
        files = self._try(title, self.tr("Dividiendo…"), engine.split, content, folder, dialog.parts, folder=folder)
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
        content = self._content(dialog.rows)
        names = [f"{self.stem} {r + 1:0{len(str(count))}}" for r in dialog.rows]
        files = self._try(title, self.tr("Exportando imágenes…"), convert.to_images, content, folder, names,
                          dialog.fmt.currentData(), dialog.dpi.value(), folder=folder)
        if files:
            QMessageBox.information(self, title, self.tr("Creados {} ficheros en {}").format(len(files), folder))

    def _export_file(self, title: str, name: str, ext: str, text: str, fn, *options):
        path = self._ask_target(title, name, ext)
        if not path:
            return None, None
        return path, self._try(title, text, fn, self._content(), path, *options,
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
        if result["reconocidas"]:
            notes.append(self.tr("Páginas escaneadas de las que va el texto reconocido, sin la imagen: {}").format(
                ", ".join(map(str, result["reconocidas"]))))
        QMessageBox.information(self, title, "\n\n".join(notes))

    def export_flat(self) -> None:
        """Campos y anotaciones pasan a formar parte de la página."""
        title = self.tr("Exportar PDF aplanado")
        if self._confirm_losses(self.document.pages):
            path, done = self._export_file(title, self.tr("{} (aplanado).pdf").format(self.stem), ".pdf",
                                           self.tr("Aplanando…"), convert.flatten)
            if done:
                self.statusBar().showMessage(self.tr("Guardado en {}").format(path), 6000)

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

    def export_pdfa(self) -> None:
        title = self.tr("Exportar PDF/A")
        if self._confirm_losses(self.document.pages):
            path, done = self._export_file(title, f"{self.stem} (PDF-A).pdf", ".pdf", self.tr("Creando PDF/A…"),
                                           convert.to_pdfa)
            if done:
                self.statusBar().showMessage(self.tr("Guardado en {}").format(path), 6000)

    # --- buscar, imprimir y ayuda ---------------------------------------------------------
    def _search(self, text: str) -> None:
        self.viewer.editor.finish()
        pages = self.document.pages
        values = {s: self.document.source_values(s) for s in {r.source for r in pages} if s is not None}
        found = self._try(self.tr("Buscar"), self.tr("Buscando…"), search.search, pages, self.session.sources, values, text)
        if found is None:
            return
        self.viewer.found = found
        here = max(0, self._current_page)
        first = next((n for n, (row, _) in enumerate(found) if row >= here), 0)
        self.find.set_results(text, len(found), first)
        self.find.text.setFocus()
        self.viewer.viewport().update()

    def _forget_search(self) -> None:
        self.viewer.found, self.viewer.found_now = [], -1
        self.find.forget()

    def _end_search(self) -> None:
        self._forget_search()
        self.viewer.viewport().update()
        self.viewer.setFocus()

    def _redact_found(self) -> None:
        by_page: dict[int, list] = {}
        for row, rects in self.viewer.found:
            by_page.setdefault(row, []).extend(rects)
        count = len(self.viewer.found)
        self.document.add_edits({row: Edit("redact", tuple(r)) for row, r in by_page.items()}, self.tr("censurar todas"))
        self._content_changed()
        self.statusBar().showMessage(self.tr("{} apariciones censuradas. Revísalas antes de guardar.").format(count)
                                     if count < search.LIMIT else
                                     self.tr("Censuradas las primeras {}: vuelve a buscar por si quedan más.").format(count), 10000)

    def print_(self) -> None:
        title = self.tr("Imprimir")
        content = self._content()
        chosen = printing.ask(title, self.stem, len(content.pages), max(0, self._current_page), self.thumbs.rows(), self)
        if not chosen:
            return
        printer, rows = chosen
        folder = self.session.new_path("")
        os.mkdir(folder)
        try:
            dpi = printing.resolution(printer)
            pictures = self._try(title, self.tr("Preparando las páginas…"), convert.pictures, content, rows, dpi, folder)
            if pictures is None:
                return
            if printing.paint(printer, pictures, dpi):
                self.statusBar().showMessage(self.tr("Enviadas {} páginas a la impresora").format(len(rows)), 6000)
            else:
                QMessageBox.warning(self, title, self.tr("No se ha podido imprimir. Revisa la impresora."))
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def show_manual(self) -> None:
        self._manual = QDialog(self, Qt.WindowType.Window)
        self._manual.setWindowTitle(self.tr("Manual de euamopdf"))
        self._manual.resize(720, 680)
        text = QTextBrowser()
        text.setMarkdown(Path(__file__).with_name("manual.md").read_text(encoding="utf-8"))
        QVBoxLayout(self._manual).addWidget(text)
        self._manual.show()

    def about(self) -> None:
        QMessageBox.about(self, self.tr("Acerca de euamopdf"), self.tr(
            "<h3>euamopdf {}</h3><p>Editor de PDF que funciona completamente sin conexión.</p>"
            "<p>Software libre con licencia AGPL-3.0 o posterior, sin ninguna garantía. El código está en "
            "https://github.com/manu-pc/euamopdf</p>"
            "<p>Usa Qt, PySide6, PyMuPDF, pikepdf, pdf2docx, pyHanko y otras librerías libres.</p>").format(__version__))

    # --- herramientas ------------------------------------------------------------------
    def recognise(self) -> None:
        title = self.tr("Reconocer texto")
        self.viewer.editor.finish()
        installed = ocr.languages()
        if not installed:
            QMessageBox.information(self, title, ocr.MISSING)
            return
        rows = self.thumbs.rows()
        dialog = OcrDialog(installed, len(rows), self)
        if not dialog.exec():
            return
        everything = dialog.scanned.isChecked()
        refs = [(i, r) for i, r in enumerate(self.document.pages) if everything or i in rows]
        layers = self._try(title, self.tr("Reconociendo texto…"), ocr.recognise, refs, self.session.sources,
                           dialog.languages.value(), self.session.new_path(".pdf"), everything)
        if layers is None:
            return
        if not layers:
            QMessageBox.information(self, title, self.tr("No hay páginas escaneadas con texto que reconocer.")
                                    if everything else self.tr("No se ha encontrado texto nuevo en esas páginas."))
            return
        self.document.set_layers(layers)
        self._content_changed()
        self.statusBar().showMessage(self.tr("Texto reconocido en {} páginas. Se conserva al guardar.").format(len(layers)), 8000)

    _last_certificate = ""  # solo la ruta, y solo durante esta sesión

    def sign(self) -> None:
        title = self.tr("Firmar con certificado")
        dialog = SignDialog(lambda *a: self._run(self.tr("Leyendo el certificado…"), sign.read_certificate, *a),
                            max(0, self._current_page), len(self.document.pages), self._last_certificate, self)
        if not dialog.exec():
            return
        options = dialog.value()
        self._last_certificate = options.path
        if not self._confirm_losses(self.document.pages):
            return
        path, done = self._export_file(title, self.tr("{} (firmado).pdf").format(self.stem), ".pdf",
                                       self.tr("Firmando…"), sign.sign, options)
        if done:
            QMessageBox.information(self, title, self.tr(
                "Firmado y guardado en {}.\n\nCualquier cambio posterior en ese fichero invalidará la firma.").format(path))

    def verify(self) -> None:
        """Firmas de los PDF tal como se abrieron, sin los cambios hechos después."""
        title = self.tr("Firmas digitales")
        lines = []
        for sid in dict.fromkeys(r.source for r in self.document.pages if r.source is not None):
            if self.session.infos[sid].signed:
                found = self._try(title, self.tr("Comprobando firmas…"), sign.verify, self.session.sources[sid])
                if found is None:
                    return
                lines += [f"{self.session.sources[sid].name}\n" + self._describe_signature(s) for s in found]
        QMessageBox.information(self, title, "\n\n".join(lines) + "\n\n" + self.tr(
            "Sin conexión no se puede saber si un certificado ha sido revocado.") if lines else
            self.tr("El documento no tiene firmas digitales."))

    def _describe_signature(self, s: sign.Signature) -> str:
        t = self.tr
        if s.error:
            state = t("✗ No se ha podido comprobar: {}").format(s.error)
        elif not s.intact:
            state = t("✗ No válida: el contenido firmado se ha modificado.")
        elif s.changes:
            state = t("✗ El documento se ha cambiado después de firmarlo.")
        elif not s.whole:
            state = t("✓ Lo firmado está intacto. Después solo se han añadido firmas o rellenado campos.")
        else:
            state = t("✓ El documento no ha cambiado desde que se firmó.")
        who = (t("Certificado emitido por una autoridad reconocida por este equipo: {}") if s.trusted
               else t("Identidad sin confirmar: este equipo no reconoce al emisor, {}")).format(s.issuer)
        when = f"{s.when.astimezone():%d/%m/%Y %H:%M}" if s.when else "?"
        return "\n".join((t("Firmado por {}, el {} según el firmante").format(s.signer, when), state, *(() if s.error else (who,))))

    def compare(self) -> None:
        title = self.tr("Comparar")
        path, _ = QFileDialog.getOpenFileName(self, self.tr("Comparar con…"), self._folder(), OPEN_FILTER)
        other = path and self._load(path)
        if not other:
            return
        names = self.stem or self.tr("actual"), Path(path).stem
        report = self.session.new_path(".pdf")
        changes = self._try(title, self.tr("Comparando…"), compare.compare, self._content(),
                            self.session.sources[other[0].source], report, names)
        info = changes and self._try(title, self.tr("Comparando…"), engine.inspect, report)
        if info:
            pages = self.session.add(report, title, "", info)
            self._compare_window = CompareWindow(Renderer(self.session, 120_000_000, self), report, pages, changes, names, self)
            self._compare_window.show()

    def batch(self) -> None:
        title = self.tr("Procesar por lotes")
        dialog = BatchDialog(ocr.languages(), self._folder(), self)
        if not dialog.exec():
            return
        folder = dialog.folder.text()
        result = self._try(title, self.tr("Procesando…"), batch.run, dialog.files.paths(), dialog.recipe(), folder,
                           dialog.password.text(), folder=folder)
        if result is None:
            return
        bad = [r for r in result if r.error]
        box = QMessageBox(QMessageBox.Icon.Warning if bad else QMessageBox.Icon.Information, title,
                          self.tr("Procesados {} de {} ficheros. Resultados en {}").format(
                              len(result) - len(bad), len(result), folder), parent=self)
        notes = [f"{os.path.basename(r.path)}: {r.error or r.notes}" for r in result if r.error or r.notes]
        if notes:
            box.setInformativeText("\n".join(notes[:8]))
        if len(notes) > 8:
            box.setDetailedText("\n".join(notes))
        box.exec()

    # --- cierre y arrastre sobre la ventana -------------------------------------------
    def _confirm_discard(self) -> bool:
        self.viewer.editor.finish()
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
