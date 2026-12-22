from __future__ import annotations

from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QRadioButton,
                               QSpinBox, QVBoxLayout)

from ..core.document import every_n, parse_ranges


class SplitDialog(QDialog):
    def __init__(self, stem: str, count: int, chapters: list[tuple[str, list[int]]], parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Dividir PDF"))
        self._stem, self._count, self._chapters = stem, count, chapters
        self.parts: list[tuple[str, list[int]]] = []

        self.by_n = QRadioButton(self.tr("Cada cierto número de páginas:"))
        self.n = QSpinBox(minimum=1, maximum=max(1, count))
        self.by_range = QRadioButton(self.tr("Por rangos (un fichero por rango):"))
        self.ranges = QLineEdit(placeholderText="1-3, 5, 8-")
        self.by_toc = QRadioButton(self.tr("Por capítulos ({} según los marcadores)").format(len(chapters)))
        self.by_toc.setEnabled(bool(chapters))
        self.by_n.setChecked(True)
        self.n.valueChanged.connect(lambda: self.by_n.setChecked(True))
        self.ranges.textEdited.connect(lambda: self.by_range.setChecked(True))
        self.error = QLabel()
        self.error.setStyleSheet("color: #b00020")

        form = QFormLayout()
        form.addRow(self.by_n, self.n)
        form.addRow(self.by_range, self.ranges)
        form.addRow(self.by_toc)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(self.tr("Elegir carpeta…"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)

    def accept(self) -> None:
        if self.by_toc.isChecked():
            width = len(str(len(self._chapters)))
            self.parts = [(f"{i:0{width}} {title}", rows) for i, (title, rows) in enumerate(self._chapters, 1)]
        else:
            try:
                groups = (every_n(self._count, self.n.value()) if self.by_n.isChecked()
                          else parse_ranges(self.ranges.text(), self._count))
            except ValueError as e:
                self.error.setText(str(e))
                return
            width = len(str(self._count))
            self.parts = [(f"{self._stem} {g[0] + 1:0{width}}" + (f"-{g[-1] + 1:0{width}}" if len(g) > 1 else ""), g)
                          for g in groups]
        super().accept()
