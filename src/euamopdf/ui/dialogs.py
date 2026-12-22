"""Diálogos de encabezado y pie, marca de agua y exportación."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QGridLayout, QLabel, QLineEdit, QPushButton, QRadioButton, QSlider,
                               QSpinBox, QVBoxLayout)

from ..core.document import parse_ranges
from ..core.marks import HeaderFooter, Watermark

B = QDialogButtonBox.StandardButton


class ColorButton(QPushButton):
    def __init__(self, color: str):
        super().__init__()
        self.setFixedWidth(60)
        self._show(color)
        self.clicked.connect(self._pick)

    def _show(self, color: str) -> None:
        self.color = color
        self.setStyleSheet(f"background-color: {color}")

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self)
        if c.isValid():
            self._show(c.name())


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
