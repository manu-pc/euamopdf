"""Barra de búsqueda, encima de las páginas."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QToolButton, QWidget


class FindBar(QWidget):
    search = Signal(str)  # texto nuevo que buscar
    show_match = Signal(int)
    redact_all = Signal()
    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.count = 0
        self.current = -1
        self._done: str | None = None  # texto al que corresponden los resultados
        self.text = QLineEdit(placeholderText=self.tr("Buscar en el documento"), clearButtonEnabled=True)
        self.text.returnPressed.connect(lambda: self.step(1))
        self.text.textEdited.connect(lambda _: self.forget())
        self.label = QLabel()
        self.previous, self.next = QToolButton(text="▲"), QToolButton(text="▼")
        self.previous.setToolTip(self.tr("Anterior (Mayús+F3)"))
        self.next.setToolTip(self.tr("Siguiente (Intro o F3)"))
        self.previous.clicked.connect(lambda: self.step(-1))
        self.next.clicked.connect(lambda: self.step(1))
        self.redact = QPushButton(self.tr("Censurar todas"))
        self.redact.clicked.connect(self.redact_all)
        close = QToolButton(text="✕")
        close.setToolTip(self.tr("Cerrar (Esc)"))
        close.clicked.connect(self.leave)
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 4, 6, 4)
        for w in (self.text, self.previous, self.next, self.label, self.redact, close):
            row.addWidget(w)
        self._show()
        self.hide()

    def start(self, text: str = "") -> None:
        if text and "\n" not in text:
            self.text.setText(text)
            self.forget()
        self.show()
        self.text.setFocus()
        self.text.selectAll()

    def step(self, by: int) -> None:
        if not self.text.text().strip():
            return
        if self._done != self.text.text():
            self.search.emit(self.text.text())
        elif self.count:
            self.current = (self.current + by) % self.count
            self._show()
            self.show_match.emit(self.current)

    def set_results(self, text: str, count: int, first: int) -> None:
        self._done, self.count, self.current = text, count, first if count else -1
        self._show()
        if count:
            self.show_match.emit(self.current)

    def forget(self) -> None:
        """El documento o el texto han cambiado: habrá que buscar otra vez."""
        self._done, self.count, self.current = None, 0, -1
        self._show()

    def _show(self) -> None:
        self.label.setText("" if self._done is None else self.tr("{} de {}").format(self.current + 1, self.count)
                           if self.count else self.tr("No aparece"))
        for w in (self.previous, self.next, self.redact):
            w.setEnabled(self.count > 0)

    def leave(self) -> None:
        self.forget()
        self.hide()
        self.closed.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.leave()
        else:
            super().keyPressEvent(event)
