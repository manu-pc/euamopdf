"""Diálogos de encabezado y pie, marca de agua y exportación."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QGridLayout, QLabel, QLineEdit, QPushButton, QRadioButton, QSlider,
                               QSpinBox, QVBoxLayout)

from ..core.document import parse_ranges
from ..core.edits import Protection
from ..core.marks import HeaderFooter, Watermark

B = QDialogButtonBox.StandardButton


class ColorButton(QPushButton):
    picked = Signal(str)

    def __init__(self, color: str):
        super().__init__()
        self.setFixedWidth(60)
        self.show_color(color)
        self.clicked.connect(self._pick)

    def show_color(self, color: str) -> None:
        self.color = color
        self.setStyleSheet(f"background-color: {color}")

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self)
        if c.isValid():
            self.show_color(c.name())
            self.picked.emit(self.color)


class _Dialog(QDialog):
    """Formulario con Aceptar/Cancelar y, si procede, «Quitar»."""

    def __init__(self, title: str, parent, remove: bool = False, ok: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.removed = False
        self.form = QFormLayout()
        buttons = QDialogButtonBox(B.Ok | B.Cancel)
        if ok:
            buttons.button(B.Ok).setText(ok)
        if remove:
            b = buttons.addButton(self.tr("Quitar"), QDialogButtonBox.ButtonRole.DestructiveRole)
            b.clicked.connect(self._remove)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.top = QVBoxLayout(self)
        self.top.addLayout(self.form)
        self.top.addWidget(buttons)

    def _remove(self) -> None:
        self.removed = True
        QDialog.accept(self)


class HeaderDialog(_Dialog):
    def __init__(self, current: HeaderFooter | None, parent=None):
        super().__init__(self.tr("Números de página, encabezado y pie"), parent, remove=current is not None)
        h = current or HeaderFooter()
        grid = QGridLayout()
        for c, text in enumerate((self.tr("Izquierda"), self.tr("Centro"), self.tr("Derecha")), 1):
            grid.addWidget(QLabel(text), 0, c)
        grid.addWidget(QLabel(self.tr("Encabezado")), 1, 0)
        grid.addWidget(QLabel(self.tr("Pie")), 2, 0)
        self.texts = [QLineEdit(t) for t in h.texts]
        for i, edit in enumerate(self.texts):
            edit.setMinimumWidth(150)
            grid.addWidget(edit, 1 + i // 3, 1 + i % 3)
        self.top.insertLayout(0, grid)
        note = QLabel(self.tr("{n} es el número de página y {total} el último. Ejemplo: Página {n} de {total}"))
        note.setEnabled(False)
        self.top.insertWidget(1, note)
        self.style_ = QComboBox()
        for label, value in (("1, 2, 3", "1"), ("i, ii, iii", "i"), ("I, II, III", "I")):
            self.style_.addItem(label, value)
        self.style_.setCurrentIndex(self.style_.findData(h.style))
        self.start = QSpinBox(minimum=0, maximum=99999, value=h.start)
        self.skip = QSpinBox(minimum=0, maximum=9999, value=h.skip)
        self.size = QDoubleSpinBox(minimum=4, maximum=72, value=h.size, decimals=1, suffix=" pt")
        self.margin = QDoubleSpinBox(minimum=0, maximum=100, value=h.margin / 72 * 25.4, decimals=0, suffix=" mm")
        self.color = ColorButton(h.color)
        for label, w in ((self.tr("Numeración:"), self.style_), (self.tr("Empezar en:"), self.start),
                         (self.tr("Páginas iniciales sin marcar:"), self.skip), (self.tr("Tamaño:"), self.size),
                         (self.tr("Distancia al borde:"), self.margin), (self.tr("Color:"), self.color)):
            self.form.addRow(label, w)

    def value(self) -> HeaderFooter | None:
        texts = tuple(e.text() for e in self.texts)
        if self.removed or not any(t.strip() for t in texts):
            return None
        return HeaderFooter(texts, self.size.value(), round(self.margin.value() / 25.4 * 72, 1),
                            self.style_.currentData(), self.start.value(), self.skip.value(), self.color.color)


class WatermarkDialog(_Dialog):
    def __init__(self, current: Watermark | None, parent=None):
        super().__init__(self.tr("Marca de agua"), parent, remove=current is not None)
        w = current or Watermark(self.tr("BORRADOR"))
        self.text = QLineEdit(w.text)
        self.opacity = QSlider(Qt.Orientation.Horizontal, minimum=5, maximum=100, value=round(w.opacity * 100))
        self.color = ColorButton(w.color)
        self.diagonal = QCheckBox(self.tr("En diagonal"), checked=w.diagonal)
        self.form.addRow(self.tr("Texto:"), self.text)
        self.form.addRow(self.tr("Opacidad:"), self.opacity)
        self.form.addRow(self.tr("Color:"), self.color)
        self.form.addRow("", self.diagonal)

    def value(self) -> Watermark | None:
        if self.removed or not self.text.text().strip():
            return None
        return Watermark(self.text.text().strip(), self.opacity.value() / 100, self.color.color,
                         self.diagonal.isChecked())


class LinkDialog(_Dialog):
    def __init__(self, count: int, uri: str = "", page: int = -1, existing: bool = False, parent=None):
        super().__init__(self.tr("Enlace"), parent, remove=existing)
        self.to_uri = QRadioButton(self.tr("Dirección web o de correo:"), checked=page < 0)
        self.uri = QLineEdit(uri, placeholderText="https://…")
        self.uri.setMinimumWidth(280)
        self.to_page = QRadioButton(self.tr("Página de este documento:"), checked=page >= 0)
        self.page = QSpinBox(minimum=1, maximum=max(1, count), value=page + 1 if page >= 0 else 1)
        self.uri.textEdited.connect(lambda: self.to_uri.setChecked(True))
        self.page.valueChanged.connect(lambda: self.to_page.setChecked(True))
        self.form.addRow(self.to_uri, self.uri)
        self.form.addRow(self.to_page, self.page)
        self.error = QLabel()
        self.error.setStyleSheet("color: #b00020")
        self.form.addRow(self.error)

    def accept(self) -> None:
        if self.to_uri.isChecked() and not clean_uri(self.uri.text()):
            self.error.setText(self.tr("Escribe una dirección http, https o de correo."))
            return
        super().accept()

    def value(self) -> tuple[str, int]:
        """(dirección, -1) o ("", fila de la página)."""
        return (clean_uri(self.uri.text()), -1) if self.to_uri.isChecked() else ("", self.page.value() - 1)


def clean_uri(text: str) -> str:
    """Dirección completa, o vacío si no es de un tipo inofensivo."""
    text = text.strip()
    if not text or any(c.isspace() for c in text):
        return ""
    scheme, sep, rest = text.partition(":")
    if sep and scheme.lower() in ("http", "https", "mailto"):
        return text if rest.strip("/") else ""
    if sep and not rest.split("/")[0].isdigit():  # javascript:, file:... pero sí «servidor:8080»
        return ""
    return f"mailto:{text}" if "@" in text and "/" not in text else f"https://{text}"


class ImagesDialog(_Dialog):
    def __init__(self, count: int, selected: list[int], parent=None):
        super().__init__(self.tr("Exportar como imágenes"), parent, ok=self.tr("Elegir carpeta…"))
        self._count = count
        self.rows: list[int] = []
        self.fmt = QComboBox()
        self.fmt.addItem(self.tr("PNG (sin pérdida)"), "png")
        self.fmt.addItem(self.tr("JPG (ocupa menos)"), "jpg")
        self.dpi = QSpinBox(minimum=36, maximum=1200, value=150, singleStep=50, suffix=self.tr(" ppp"))
        self.pages = QLineEdit(placeholderText=self.tr("todas"))
        if 1 < len(selected) < count:
            self.pages.setText(", ".join(str(r + 1) for r in selected))
        self.error = QLabel()
        self.error.setStyleSheet("color: #b00020")
        self.form.addRow(self.tr("Formato:"), self.fmt)
        self.form.addRow(self.tr("Resolución:"), self.dpi)
        self.form.addRow(self.tr("Páginas:"), self.pages)
        self.form.addRow(self.error)

    def accept(self) -> None:
        try:
            groups = parse_ranges(self.pages.text(), self._count) if self.pages.text().strip() else [range(self._count)]
        except ValueError as e:
            self.error.setText(str(e))
            return
        self.rows = sorted({r for g in groups for r in g})
        super().accept()


class ChoiceDialog(_Dialog):
    """Elegir una entre pocas opciones explicadas."""

    def __init__(self, title: str, options: list[tuple[object, str]], default: int, parent=None):
        super().__init__(title, parent, ok=self.tr("Guardar como…"))
        self._buttons = []
        for i, (value, text) in enumerate(options):
            b = QRadioButton(text, checked=i == default)
            self._buttons.append((b, value))
            self.form.addRow(b)

    def value(self):
        return next(v for b, v in self._buttons if b.isChecked())


class ProtectDialog(_Dialog):
    def __init__(self, current: Protection | None, parent=None):
        super().__init__(self.tr("Proteger con contraseña"), parent, remove=current is not None)
        p = current or Protection()
        self.edits = [QLineEdit(t, echoMode=QLineEdit.EchoMode.Password) for t in (p.user, p.user, p.owner, p.owner)]
        self.user, self.user2, self.owner, self.owner2 = self.edits
        self.allow = [QCheckBox(self.tr(t), checked=v) for t, v in (
            ("Imprimir", p.can_print), ("Copiar texto e imágenes", p.can_copy), ("Modificar, anotar y rellenar", p.can_modify))]
        self.error = QLabel()
        self.error.setStyleSheet("color: #b00020")
        self.form.addRow(self.tr("Contraseña para abrirlo:"), self.user)
        self.form.addRow(self.tr("Repetir:"), self.user2)
        self.form.addRow(self.tr("Contraseña de permisos (opcional):"), self.owner)
        self.form.addRow(self.tr("Repetir:"), self.owner2)
        for i, box in enumerate(self.allow):
            self.form.addRow(self.tr("Sin ella se puede:") if i == 0 else "", box)
        note = QLabel(self.tr("Se aplica al guardar. Sin la contraseña no se podrá recuperar el documento.\n"
                              "Los permisos son orientativos: algunos programas no los respetan."))
        note.setEnabled(False)
        self.form.addRow(note)
        self.form.addRow(self.error)
        self.owner.textChanged.connect(self._sync)
        self._sync()

    def _sync(self) -> None:
        for box in self.allow:
            box.setEnabled(bool(self.owner.text()))

    def accept(self) -> None:
        user, user2, owner, owner2 = (e.text() for e in self.edits)
        error = ""
        if user != user2 or owner != owner2:
            error = self.tr("Las contraseñas no coinciden.")
        elif not user and not owner:
            error = self.tr("Escribe una contraseña.")
        elif user == owner:
            error = self.tr("La contraseña de permisos debe ser distinta de la de abrir.")
        elif any(len(x.encode()) > 127 for x in (user, owner)):
            error = self.tr("La contraseña es demasiado larga.")
        self.error.setText(error)
        if not error:
            super().accept()

    def value(self) -> Protection | None:
        if self.removed:
            return None
        if not self.owner.text():
            return Protection(self.user.text())
        return Protection(self.user.text(), self.owner.text(), *(b.isChecked() for b in self.allow))
