"""Diálogos de las herramientas: reconocer texto, firmar, comparar y procesar por lotes."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QRadioButton,
                               QSpinBox, QSplitter, QVBoxLayout, QWidget)

from ..core import batch, ocr
from ..core.compare import Change
from ..core.document import Document, PageRef
from ..core.edits import Field
from ..core.engine import PdfError
from ..core.sign import CORNERS, SignOptions
from .dialogs import HeaderDialog, WatermarkDialog, _Dialog
from .thumbs import OPENABLE, ThumbView
from .viewer import Viewer

LAST = Qt.ItemDataRole.UserRole


def _error_label() -> QLabel:
    label = QLabel(wordWrap=True)
    label.setStyleSheet("color: #b00020")
    return label


class _Languages(QWidget):
    def __init__(self, installed: list[str], chosen=()):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        default = chosen or [x for x in installed if x in ("spa", "glg")] or installed[:1]
        self.boxes = {x: QCheckBox(ocr.NAMES.get(x, x), checked=x in default) for x in installed[:12]}
        for box in self.boxes.values():
            row.addWidget(box)

    def value(self) -> tuple[str, ...]:
        return tuple(x for x, box in self.boxes.items() if box.isChecked())

    def choose(self, langs) -> None:
        for x, box in self.boxes.items():
            box.setChecked(x in langs)


class OcrDialog(_Dialog):
    def __init__(self, installed: list[str], selected: int, parent=None):
        super().__init__(self.tr("Reconocer texto (OCR)"), parent, ok=self.tr("Reconocer"))
        self.languages = _Languages(installed)
        self.scanned = QRadioButton(self.tr("Las páginas escaneadas de todo el documento"), checked=True)
        self.chosen = QRadioButton(self.tr("Las {} páginas seleccionadas").format(selected) if selected != 1
                                   else self.tr("La página seleccionada"))
        self.chosen.setEnabled(selected > 0)
        self.error = _error_label()
        note = QLabel(self.tr("La página se ve igual: se le añade el texto por debajo para poder buscarlo,\n"
                              "copiarlo y censurarlo. Reconoce mejor las páginas que se ven derechas."))
        note.setEnabled(False)
        self.form.addRow(self.tr("Idiomas:"), self.languages)
        self.form.addRow(self.tr("Páginas:"), self.scanned)
        self.form.addRow("", self.chosen)
        self.form.addRow(note)
        self.form.addRow(self.error)

    def accept(self) -> None:
        if not self.languages.value():
            self.error.setText(self.tr("Elige al menos un idioma."))
            return
        super().accept()


class SignDialog(_Dialog):
    """`check(ruta, contraseña)` devuelve el certificado o lanza PdfError."""

    def __init__(self, check, page: int, count: int, last: str = "", parent=None):
        super().__init__(self.tr("Firmar con certificado"), parent, ok=self.tr("Firmar y guardar como…"))
        self._check = check
        self.path = QLineEdit(last, placeholderText=".p12, .pfx")
        self.path.setMinimumWidth(300)
        browse = QPushButton(self.tr("Buscar…"))
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.path)
        row.addWidget(browse)
        self.password = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.reason, self.location = QLineEdit(), QLineEdit()
        self.corner = QComboBox()
        for value, text in zip(("", *CORNERS), ("No, firma invisible", "Abajo a la izquierda", "Abajo a la derecha",
                                                "Arriba a la izquierda", "Arriba a la derecha")):
            self.corner.addItem(self.tr(text), value)
        self.page = QSpinBox(minimum=1, maximum=count, value=page + 1)
        self.page.setEnabled(False)
        self.corner.currentIndexChanged.connect(lambda i: self.page.setEnabled(i > 0))
        self.error = _error_label()
        note = QLabel(self.tr("El certificado y su contraseña no se guardan. La fecha es la de este equipo:\n"
                              "sin conexión no se puede añadir un sello de tiempo oficial."))
        note.setEnabled(False)
        self.form.addRow(self.tr("Certificado:"), row)
        self.form.addRow(self.tr("Contraseña del certificado:"), self.password)
        self.form.addRow(self.tr("Motivo (opcional):"), self.reason)
        self.form.addRow(self.tr("Lugar (opcional):"), self.location)
        self.form.addRow(self.tr("Mostrarla en la página:"), self.corner)
        self.form.addRow(self.tr("Página:"), self.page)
        self.form.addRow(note)
        self.form.addRow(self.error)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, self.tr("Certificado"), os.path.dirname(self.path.text()),
                                              "Certificados (*.p12 *.pfx *.P12 *.PFX)")
        if path:
            self.path.setText(path)

    def accept(self) -> None:
        if not self.path.text().strip():
            self.error.setText(self.tr("Elige el fichero del certificado."))
            return
        try:
            cert = self._check(self.path.text().strip(), self.password.text())
        except PdfError as e:
            self.error.setText(str(e))
            return
        if not cert.current:
            self.error.setText(self.tr("El certificado de {} no está en vigor: vale del {} al {}.").format(
                cert.subject, f"{cert.since:%d/%m/%Y}", f"{cert.until:%d/%m/%Y}"))
            return
        super().accept()

    def value(self) -> SignOptions:
        return SignOptions(self.path.text().strip(), self.password.text(), self.reason.text().strip(),
                           self.location.text().strip(), self.corner.currentData(), self.page.value() - 1)


class FieldDialog(_Dialog):
    KINDS = (("text", "Texto"), ("multiline", "Texto de varias líneas"), ("check", "Casilla"), ("combo", "Lista desplegable"))

    def __init__(self, current: Field, taken: set[str], parent=None):
        super().__init__(self.tr("Campo de formulario"), parent)
        self._taken = taken
        self.name = QLineEdit(current.name)
        self.kind = QComboBox()
        for value, text in self.KINDS:
            self.kind.addItem(self.tr(text), value)
        self.kind.setCurrentIndex(self.kind.findData("multiline" if current.multiline else current.kind))
        self.value_ = QLineEdit(current.value if current.kind != "check" else "")
        self.checked = QCheckBox(self.tr("Marcada"), checked=current.value == "Yes")
        self.options = QLineEdit("; ".join(label for _, label in current.choices),
                                 placeholderText=self.tr("Primera; Segunda; Tercera"))
        self.limit = QSpinBox(maximum=10000, value=current.max_length, specialValueText=self.tr("sin límite"))
        self.error = _error_label()
        self.form.addRow(self.tr("Nombre:"), self.name)
        self.form.addRow(self.tr("Tipo:"), self.kind)
        self.form.addRow(self.tr("Opciones, separadas por «;»:"), self.options)
        self.form.addRow(self.tr("Valor inicial:"), self.value_)
        self.form.addRow("", self.checked)
        self.form.addRow(self.tr("Máximo de caracteres:"), self.limit)
        self.form.addRow(self.error)
        self.kind.currentIndexChanged.connect(self._sync)
        self._sync()

    def _sync(self) -> None:
        kind = self.kind.currentData()
        for widget, on in ((self.options, kind == "combo"), (self.value_, kind != "check"), (self.checked, kind == "check"),
                           (self.limit, kind in ("text", "multiline"))):
            self.form.setRowVisible(widget, on)

    def _choices(self) -> list[str]:
        return list(dict.fromkeys(x.strip() for x in self.options.text().split(";") if x.strip()))

    def accept(self) -> None:
        name, error = self.name.text().strip(), ""
        if not name or "." in name:
            error = self.tr("Escribe un nombre, sin puntos.")
        elif name in self._taken:
            error = self.tr("Ya hay un campo con ese nombre.")
        elif self.kind.currentData() == "combo" and not self._choices():
            error = self.tr("Escribe las opciones de la lista.")
        elif self.kind.currentData() == "combo" and self.value_.text() and self.value_.text() not in self._choices():
            error = self.tr("El valor inicial tiene que ser una de las opciones.")
        self.error.setText(error)
        if not error:
            super().accept()

    def value(self) -> Field:
        kind, name = self.kind.currentData(), self.name.text().strip()
        none = (0.0,) * 4
        if kind == "check":
            return Field(name, "check", none, "Yes" if self.checked.isChecked() else "Off")
        if kind == "combo":
            return Field(name, "combo", none, self.value_.text(), choices=tuple((x, x) for x in self._choices()))
        limit = self.limit.value()
        text = self.value_.text()[:limit or None]
        return Field(name, "text", none, text, multiline=kind == "multiline", max_length=limit)


class CompareWindow(QDialog):
    """Informe de la comparación: cambios a la izquierda y páginas enfrentadas a la derecha."""

    def __init__(self, renderer, report: str, pages: list[PageRef], changes: list[Change], names, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(self.tr("Comparar: {} y {}").format(*names))
        self.resize(1150, 760)
        self._report, self._renderer = report, renderer
        different = [n for n, c in enumerate(changes) if not c.equal]
        summary = QLabel(self.tr("No se han encontrado diferencias.") if not different else
                         self.tr("{} de {} páginas con diferencias.\nRojo: quitado. Verde: añadido.\n"
                                 "Azul: se ve distinto.").format(len(different), len(changes)))
        self.list = QListWidget()
        for n in different:
            item = QListWidgetItem(self._describe(changes[n]))
            item.setData(LAST, n)
            self.list.addItem(item)
        self.viewer = Viewer(renderer)
        self.viewer.set_document(Document(pages))
        self.list.currentItemChanged.connect(lambda item, _: item and self.viewer.go_to(item.data(LAST)))
        save = QPushButton(self.tr("Guardar informe…"))
        save.clicked.connect(self._save)
        side = QWidget()
        column = QVBoxLayout(side)
        for w in (summary, self.list, save):
            column.addWidget(w)
        split = QSplitter()
        split.addWidget(side)
        split.addWidget(self.viewer)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 880])
        QVBoxLayout(self).addWidget(split)

    def _describe(self, c: Change) -> str:
        if c.b is None:
            return self.tr("Página {}: quitada").format(c.a + 1)
        if c.a is None:
            return self.tr("Página {} nueva").format(c.b + 1)
        where = self.tr("Página {}").format(c.a + 1) + (f" → {c.b + 1}" if c.a != c.b else "")
        if c.look:
            return where + self.tr(": cambia el aspecto")
        return where + f": −{c.removed} +{c.added} " + self.tr("palabras")

    def _save(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, self.tr("Guardar informe"), self.tr("comparación.pdf"), "PDF (*.pdf)")
        if path:
            try:
                shutil.copyfile(self._report, path if path.lower().endswith(".pdf") else path + ".pdf")
            except OSError as e:
                QMessageBox.warning(self, self.tr("Guardar informe"), e.strerror or str(e))

    def done(self, result: int) -> None:
        self._renderer.close()
        super().done(result)


class _Files(QListWidget):
    def __init__(self):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAcceptDrops(True)

    def add(self, paths) -> None:
        have = set(self.paths())
        for path in map(os.path.abspath, paths):
            if path not in have and Path(path).suffix.lower() in OPENABLE:
                item = QListWidgetItem(os.path.basename(path))
                item.setData(LAST, path)
                item.setToolTip(path)
                self.addItem(item)
                have.add(path)

    def paths(self) -> list[str]:
        return [self.item(i).data(LAST) for i in range(self.count())]

    def dragEnterEvent(self, event) -> None:
        event.setAccepted(bool(ThumbView.file_paths(event.mimeData())))

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, event) -> None:
        self.add(ThumbView.file_paths(event.mimeData()))
        event.acceptProposedAction()


def recipes_folder() -> Path:
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation), "recetas")


class BatchDialog(_Dialog):
    def __init__(self, installed: list[str], folder: str, parent=None):
        super().__init__(self.tr("Procesar por lotes"), parent, ok=self.tr("Procesar"))
        self._header = self._mark = None
        self.files = _Files()
        self.files.setMinimumSize(460, 130)
        add, drop = QPushButton(self.tr("Añadir ficheros…")), QPushButton(self.tr("Quitar de la lista"))
        add.clicked.connect(self._add)
        drop.clicked.connect(lambda: [self.files.takeItem(self.files.row(i)) for i in self.files.selectedItems()])
        self.recipes = QComboBox()
        save, delete = QPushButton(self.tr("Guardar receta…")), QPushButton(self.tr("Borrar receta"))
        save.clicked.connect(self._save_recipe)
        delete.clicked.connect(self._delete_recipe)
        self.ocr = QCheckBox(self.tr("Reconocer el texto de las páginas escaneadas"))
        self.languages = _Languages(installed)
        self.languages.setEnabled(False)
        self.ocr.setEnabled(bool(installed))
        if not installed:
            self.ocr.setToolTip(ocr.MISSING)
        self.ocr.toggled.connect(self.languages.setEnabled)
        self.header, self.mark = QCheckBox(self.tr("Números, encabezado y pie")), QCheckBox(self.tr("Marca de agua"))
        self.header.clicked.connect(self._ask_header)
        self.mark.clicked.connect(self._ask_mark)
        self.clean = QCheckBox(self.tr("Quitar metadatos"))
        self.flatten = QCheckBox(self.tr("Aplanar campos y anotaciones"))
        self.output = QComboBox()
        for value, text in batch.OUTPUTS.items():
            self.output.addItem(self.tr(text), value)
        self.level = QComboBox()
        for value, text in (("alta", "Calidad alta"), ("media", "Calidad media"), ("baja", "Tamaño mínimo")):
            self.level.addItem(self.tr(text), value)
        self.dpi = QSpinBox(minimum=36, maximum=1200, value=150, singleStep=50, suffix=self.tr(" ppp"))
        self.output.currentIndexChanged.connect(self._sync)
        self.folder = QLineEdit(folder)
        browse = QPushButton(self.tr("Buscar…"))
        browse.clicked.connect(self._browse)
        self.password = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.error = _error_label()

        def row(*widgets) -> QHBoxLayout:
            box = QHBoxLayout()
            for w in widgets:
                box.addWidget(w)
            return box
        self.form.addRow(self.tr("Receta:"), row(self.recipes, save, delete))
        self.form.addRow(self.files)
        self.form.addRow(row(add, drop))
        self.form.addRow(self.ocr)
        self.form.addRow("", self.languages)
        self.form.addRow(row(self.header, self.mark))
        self.form.addRow(row(self.clean, self.flatten))
        self.form.addRow(self.tr("Convertir a:"), self.output)
        self.form.addRow(self.tr("Compresión:"), self.level)
        self.form.addRow(self.tr("Resolución:"), self.dpi)
        self.form.addRow(self.tr("Contraseña de los PDF, si la piden:"), self.password)
        self.form.addRow(self.tr("Guardar en:"), row(self.folder, browse))
        self.form.addRow(self.error)
        self._sync()
        self._list_recipes()
        self.recipes.activated.connect(self._load_recipe)

    def _sync(self) -> None:
        self.form.setRowVisible(self.level, self.output.currentData() == "compress")
        self.form.setRowVisible(self.dpi, self.output.currentData() in ("png", "jpg"))

    def _add(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, self.tr("Añadir ficheros"), self.folder.text(),
                                                f"({' '.join(f'*{e} *{e.upper()}' for e in OPENABLE)})")
        self.files.add(paths)

    def _browse(self) -> None:
        if path := QFileDialog.getExistingDirectory(self, self.tr("Carpeta de destino"), self.folder.text()):
            self.folder.setText(path)

    def _ask_header(self, on: bool) -> None:
        if on:
            dialog = HeaderDialog(self._header, self)
            self._header = dialog.value() if dialog.exec() else None
            self.header.setChecked(bool(self._header))

    def _ask_mark(self, on: bool) -> None:
        if on:
            dialog = WatermarkDialog(self._mark, self)
            self._mark = dialog.value() if dialog.exec() else None
            self.mark.setChecked(bool(self._mark))

    # --- recetas ---------------------------------------------------------------
    def recipe(self) -> batch.Recipe:
        return batch.Recipe(self.output.currentData(), self.languages.value() if self.ocr.isChecked() else (),
                            self._header if self.header.isChecked() else None, self._mark if self.mark.isChecked() else None,
                            self.clean.isChecked(), self.flatten.isChecked(), self.level.currentData(), self.dpi.value())

    def show_recipe(self, r: batch.Recipe) -> None:
        self._header, self._mark = r.header, r.watermark
        self.header.setChecked(bool(r.header))
        self.mark.setChecked(bool(r.watermark))
        self.ocr.setChecked(bool(r.ocr) and self.ocr.isEnabled())
        if r.ocr:
            self.languages.choose(r.ocr)
        self.clean.setChecked(r.clean)
        self.flatten.setChecked(r.flatten)
        self.output.setCurrentIndex(self.output.findData(r.output))
        self.level.setCurrentIndex(self.level.findData(r.level))
        self.dpi.setValue(r.dpi)
        self.error.setText(self.tr("La receta reconoce texto, pero falta Tesseract o alguno de sus idiomas.")
                           if set(r.ocr) - set(self.languages.boxes) else "")

    def _list_recipes(self, current: str = "") -> None:
        self.recipes.clear()
        self.recipes.addItem(self.tr("(sin receta)"), "")
        for path in sorted(recipes_folder().glob("*.json")):
            self.recipes.addItem(path.stem, str(path))
        self.recipes.setCurrentIndex(max(0, self.recipes.findText(current)) if current else 0)

    def _load_recipe(self) -> None:
        if path := self.recipes.currentData():
            try:
                self.show_recipe(batch.load(Path(path).read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, PdfError) as e:
                self.error.setText(str(e))

    def _save_recipe(self) -> None:
        name, ok = QInputDialog.getText(self, self.tr("Guardar receta"), self.tr("Nombre:"), QLineEdit.EchoMode.Normal,
                                        self.recipes.currentText() if self.recipes.currentData() else "")
        name = "".join(c for c in name.strip() if c not in '/\\:*?"<>|').strip(" .")
        if not ok or not name:
            return
        path = recipes_folder() / f"{name}.json"
        if path.exists() and QMessageBox.question(self, self.tr("Guardar receta"), self.tr(
                "Ya existe la receta «{}». ¿Sustituirla?").format(name)) != QMessageBox.StandardButton.Yes:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(batch.dump(self.recipe()), encoding="utf-8")
        except OSError as e:
            self.error.setText(e.strerror or str(e))
        self._list_recipes(name)

    def _delete_recipe(self) -> None:
        path = self.recipes.currentData()
        if path and QMessageBox.question(self, self.tr("Borrar receta"), self.tr("¿Borrar la receta «{}»?").format(
                self.recipes.currentText())) == QMessageBox.StandardButton.Yes:
            Path(path).unlink(missing_ok=True)
            self._list_recipes()

    def accept(self) -> None:
        error = ""
        if not self.files.count():
            error = self.tr("Añade algún fichero.")
        elif not os.path.isdir(self.folder.text()):
            error = self.tr("La carpeta de destino no existe.")
        elif self.ocr.isChecked() and not self.languages.value():
            error = self.tr("Elige al menos un idioma.")
        self.error.setText(error)
        if not error:
            super().accept()
