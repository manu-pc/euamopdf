"""Firma como imagen: dibujada con el ratón o cargada de un fichero."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QStandardPaths, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

INK = QColor("#10206a")
MAX_SIDE = 1200


def stored_path() -> Path:
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation), "firma.png")


def trim(image: QImage) -> QImage:
    """Recorta los bordes transparentes."""
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    data = bytes(image.constBits())
    rows = [y for y in range(h) if any(data[y * stride + 3:y * stride + 4 * w:4])]
    if not rows:
        return QImage()
    columns = [x for x in range(w) if any(data[x * 4 + 3::stride])]
    return image.copy(QRect(columns[0], rows[0], columns[-1] - columns[0] + 1, rows[-1] - rows[0] + 1))


def drop_white(image: QImage) -> QImage:
    """Vuelve transparente el papel de una firma escaneada, con borde suave."""
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    data = bytearray(bytes(image.constBits()))
    for y in range(h):
        for i in range(y * stride, y * stride + 4 * w, 4):
            light = min(data[i], data[i + 1], data[i + 2])
            alpha = 0 if light >= 220 else 255 if light <= 140 else (220 - light) * 255 // 80
            data[i + 3] = min(data[i + 3], alpha)
    return QImage(bytes(data), w, h, stride, QImage.Format.Format_RGBA8888).copy()


class Pad(QWidget):
    """Lienzo para firmar; también muestra la imagen elegida."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(480, 180)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.strokes: list[list[QPointF]] = []
        self.image = QImage()

    def mousePressEvent(self, event) -> None:
        self.image = QImage()
        self.strokes.append([event.position()])
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self.strokes:
            self.strokes[-1].append(event.position())
            self.update()

    def clear(self) -> None:
        self.strokes, self.image = [], QImage()
        self.update()

    def _draw(self, p: QPainter) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(INK, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        for s in self.strokes:
            path = QPainterPath(s[0])
            for a, b in zip(s, s[1:]):  # curvas por los puntos medios: trazo más suave
                path.quadTo(a, (a + b) / 2)
            path.lineTo(s[-1] + QPointF(0.1, 0))
            p.drawPath(path)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.GlobalColor.white)
        p.setPen(QColor("#bbbbbb"))
        p.drawLine(30, 140, self.width() - 30, 140)
        if not self.image.isNull():
            pix = QPixmap.fromImage(self.image).scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                       Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap((self.width() - pix.width()) // 2, (self.height() - pix.height()) // 2, pix)
        self._draw(p)

    def result(self) -> QImage:
        if not self.image.isNull():
            return trim(self.image)
        image = QImage(self.size() * 2, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        p = QPainter(image)
        p.scale(2, 2)
        self._draw(p)
        p.end()
        return trim(image)


class SignatureDialog(QDialog):
    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Firma"))
        self._folder = folder
        self.image = QImage()
        self.pad = Pad()
        clear = QPushButton(self.tr("Borrar"))
        clear.clicked.connect(self.pad.clear)
        load = QPushButton(self.tr("Cargar imagen…"))
        load.clicked.connect(self._load)
        self.transparent = QCheckBox(self.tr("Quitar el fondo blanco al cargar"), checked=True)
        self.remember = QCheckBox(self.tr("Recordar esta firma en este equipo (sin cifrar)"),
                                  checked=stored_path().exists())
        if stored_path().exists():
            self.pad.image = QImage(str(stored_path()))
        row = QHBoxLayout()
        for w in (clear, load, self.transparent):
            row.addWidget(w)
        row.addStretch()
        note = QLabel(self.tr("Es solo una imagen: no equivale a una firma digital con certificado."))
        note.setEnabled(False)
        B = QDialogButtonBox.StandardButton
        buttons = QDialogButtonBox(B.Ok | B.Cancel)
        buttons.button(B.Ok).setText(self.tr("Colocar en la página"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(self.tr("Firma con el ratón o carga una imagen:")))
        layout.addWidget(self.pad)
        layout.addLayout(row)
        layout.addWidget(self.remember)
        layout.addWidget(note)
        layout.addWidget(buttons)

    def _load(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, self.tr("Imagen de la firma"), self._folder,
                                              self.tr("Imágenes (*.png *.jpg *.jpeg *.bmp *.webp)"))
        if path:
            self.load(path)

    def load(self, path: str) -> None:
        image = QImage(path)
        if image.isNull():
            QMessageBox.warning(self, self.windowTitle(), self.tr("No se puede leer la imagen."))
            return
        if max(image.width(), image.height()) > MAX_SIDE:
            image = image.scaled(MAX_SIDE, MAX_SIDE, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        self.pad.clear()
        self.pad.image = drop_white(image) if self.transparent.isChecked() else image

    def accept(self) -> None:
        self.image = self.pad.result()
        if self.image.isNull():
            return
        path = stored_path()
        if self.remember.isChecked():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o600)
            os.chmod(path, 0o600)
            self.image.save(str(path))
        elif path.exists():
            path.unlink()
        super().accept()
