"""Visor continuo: solo dibuja las páginas visibles."""
from __future__ import annotations

from bisect import bisect_right

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QAbstractScrollArea, QToolTip

from ..core.document import Document, Pages
from .editing import Editor
from .render import Renderer

GAP = 14
BASE = 96 / 72  # 100 % = tamaño real a 96 ppp


class Viewer(QAbstractScrollArea):
    page_changed = Signal(int)
    zoom_changed = Signal(float)

    def __init__(self, renderer: Renderer, parent=None):
        super().__init__(parent)
        self.renderer = renderer
        self.document = Document()
        self._pages: Pages = ()
        self._tops: list[int] = []
        self._zoom = 1.0
        self._fit = True
        self._current = -1
        self.found: list[tuple[int, tuple]] = []  # apariciones de lo buscado: fila y rectángulos
        self.found_now = -1
        self.editor = Editor(self)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        renderer.ready.connect(self.viewport().update)
        self.verticalScrollBar().valueChanged.connect(self._track)

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def scale(self) -> float:
        """Píxeles de pantalla por punto."""
        return self._zoom * BASE

    def refresh(self) -> None:
        """Ha cambiado el contenido, pero no el número ni el tamaño de las páginas."""
        self._pages = self.document.pages
        self.viewport().update()

    def page_rect(self, row: int) -> QRect:
        w, h = self._size(row)
        x = max(GAP, (self.viewport().width() - w) // 2) - self.horizontalScrollBar().value()
        return QRect(x, self._tops[row] - self.verticalScrollBar().value(), w, h)

    def row_at(self, pos: QPointF) -> int | None:
        row = bisect_right(self._tops, pos.y() + self.verticalScrollBar().value()) - 1
        return row if row >= 0 and self.page_rect(row).contains(pos.toPoint()) else None

    def reveal(self, rect: QRectF) -> None:
        view, bar = self.viewport().rect(), self.verticalScrollBar()
        if rect.top() < 0 or rect.bottom() > view.height():
            bar.setValue(bar.value() + round(rect.center().y() - view.height() / 2))

    def set_document(self, document: Document) -> None:
        self.editor.finish(False)
        self.document = document
        self._pages = document.pages
        self._layout()
        self._current = -1
        self._track()

    def set_zoom(self, zoom: float) -> None:
        self._fit = False
        self._apply_zoom(zoom)

    def fit_width(self) -> None:
        self._fit = True
        self._layout()

    def _apply_zoom(self, zoom: float) -> None:
        bar = self.verticalScrollBar()
        frac = bar.value() / max(1, self._height)
        self._zoom = max(0.1, min(zoom, 6.0))
        self._layout()
        bar.setValue(round(frac * self._height))

    def _size(self, i: int) -> tuple[int, int]:
        w, h = self._pages[i].view_size
        k = self._zoom * BASE
        return max(1, round(w * k)), max(1, round(h * k))

    _height = 0
    _width = 0

    def _layout(self) -> None:
        self.editor.finish()  # el editor abierto está colocado para el zoom anterior
        view = self.viewport()
        if self._fit and self._pages:
            widest = max(p.view_size[0] for p in self._pages)
            self._zoom = max(0.1, min((view.width() - 2 * GAP) / (widest * BASE), 6.0))
        self._tops, y, self._width = [], GAP, 0
        for i in range(len(self._pages)):
            w, h = self._size(i)
            self._tops.append(y)
            self._width = max(self._width, w)
            y += h + GAP
        self._height = y
        v, h = self.verticalScrollBar(), self.horizontalScrollBar()
        v.setRange(0, max(0, y - view.height()))
        v.setPageStep(view.height())
        v.setSingleStep(50)
        h.setRange(0, max(0, self._width + 2 * GAP - view.width()))
        h.setPageStep(view.width())
        view.update()
        self.zoom_changed.emit(self._zoom)

    def go_to(self, row: int) -> None:
        if 0 <= row < len(self._tops):
            self.verticalScrollBar().setValue(self._tops[row] - GAP // 2)

    def show_found(self, n: int) -> None:
        self.found_now = n
        row, rects = self.found[n]
        rect = self.editor._view_rect(row, rects[0])
        if not self.viewport().rect().contains(rect.toRect()):
            for bar, middle, size in ((self.verticalScrollBar(), rect.center().y(), self.viewport().height()),
                                      (self.horizontalScrollBar(), rect.center().x(), self.viewport().width())):
                bar.setValue(bar.value() + round(middle - size / 2))
        self.viewport().update()

    def _track(self) -> None:
        self.editor.finish()
        self.viewport().update()
        middle = self.verticalScrollBar().value() + self.viewport().height() // 3
        row = max(0, bisect_right(self._tops, middle) - 1) if self._tops else -1
        if row != self._current:
            self._current = row
            self.page_changed.emit(row)

    def resizeEvent(self, event) -> None:
        bar = self.verticalScrollBar()
        frac = bar.value() / max(1, self._height)
        self._layout()
        bar.setValue(round(frac * self._height))

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(self._zoom * 1.0015 ** event.angleDelta().y())
        else:
            super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.editor.press(event.position(), bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.editor.move(event.position())

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.editor.release()

    def mouseDoubleClickEvent(self, event) -> None:
        self.editor.double_click(event.position())

    def contextMenuEvent(self, event) -> None:
        self.editor.context_menu(QPointF(event.pos()), event.globalPos())

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.editor.delete()
        elif event.key() == Qt.Key.Key_Escape:
            self.editor.clear()
            self.editor.tool_finished.emit()
        else:
            super().keyPressEvent(event)

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            QToolTip.showText(event.globalPos(), self.editor.tooltip(QPointF(event.pos())), self)
            return True
        return super().viewportEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        view = self.viewport().rect()
        p.fillRect(view, self.palette().dark().color())
        top = self.verticalScrollBar().value()
        first = max(0, bisect_right(self._tops, top) - 1)
        visible = []
        for i in range(first, len(self._pages)):
            if self._tops[i] > top + view.height():
                break
            visible.append(i)
        scale = self._zoom * BASE * self.devicePixelRatioF()
        for i in reversed(visible):  # la cola atiende antes lo último: la primera visible
            ref = self._pages[i]
            rect = self.page_rect(i)
            values = self.document.source_values(ref.source)
            p.fillRect(rect, Qt.GlobalColor.white)
            pix = self.renderer.get(ref, scale, values)
            if pix:
                p.drawPixmap(rect, pix)
            elif self.renderer.failed(ref, scale, values):
                p.setPen(QColor("#b00020"))
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.tr("No se puede mostrar esta página"))
            layer = self.renderer.get_marks(ref, self.document.page_marks(i), scale)
            if layer:
                p.drawPixmap(rect, layer)
            for n, (row, rects) in enumerate(self.found):
                if row == i:
                    for r in rects:
                        p.fillRect(self.editor._view_rect(i, r), QColor(255, 120, 0, 130) if n == self.found_now
                                   else QColor(255, 220, 0, 90))
            self.editor.paint(p, i)
