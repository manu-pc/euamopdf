"""Rejilla de miniaturas con selección múltiple y reordenación arrastrando."""
from __future__ import annotations

from PySide6.QtCore import QAbstractListModel, QItemSelectionModel, QMimeData, QModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QPainter, QPen
from PySide6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate

from ..core.convert import IMAGES, OFFICE
from ..core.document import Document, PageRef
from .render import Renderer

BOX = QSize(130, 170)
CELL = QSize(154, 204)
OPENABLE = (".pdf", *IMAGES, *OFFICE)
MIME = "application/x-euamopdf-pages"


class PageModel(QAbstractListModel):
    def __init__(self, document: Document, parent=None):
        super().__init__(parent)
        self.document = document

    def reset(self, document: Document) -> None:
        self.beginResetModel()
        self.document = document
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.document.pages)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            return str(index.row() + 1)
        if role == Qt.ItemDataRole.UserRole:
            return self.document.pages[index.row()]
        return None

    def flags(self, index):
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled


class PageDelegate(QStyledItemDelegate):
    def __init__(self, renderer: Renderer, parent=None):
        super().__init__(parent)
        self._renderer = renderer

    def sizeHint(self, option, index) -> QSize:
        return CELL

    def paint(self, p: QPainter, option, index) -> None:
        ref: PageRef = index.data(Qt.ItemDataRole.UserRole)
        pal = option.palette
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        p.save()
        if selected:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(pal.highlight())
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(option.rect.adjusted(3, 3, -3, -3), 6, 6)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        w, h = ref.view_size
        scale = min(BOX.width() / w, BOX.height() / h)
        page = QRect(0, 0, max(1, round(w * scale)), max(1, round(h * scale)))
        page.moveCenter(QRect(option.rect.x(), option.rect.y() + 8, CELL.width(), BOX.height()).center())
        p.fillRect(page, Qt.GlobalColor.white)
        ratio = p.device().devicePixelRatioF()
        document = index.model().document
        values = document.source_values(ref.source)
        pix = self._renderer.get(ref, scale * ratio, values)
        if pix:
            p.drawPixmap(page, pix)
        elif self._renderer.failed(ref, scale * ratio, values):
            p.setPen(QColor("#b00020"))
            p.drawText(page, Qt.AlignmentFlag.AlignCenter, self.tr("ilegible"))
        layer = self._renderer.get_marks(ref, document.page_marks(index.row()), scale * ratio)
        if layer:
            p.drawPixmap(page, layer)
        p.setPen(QColor(0, 0, 0, 70))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(page.adjusted(0, 0, -1, -1))
        p.setPen(pal.highlightedText().color() if selected else pal.text().color())
        p.drawText(option.rect.adjusted(0, BOX.height() + 10, 0, -4),
                   Qt.AlignmentFlag.AlignCenter, index.data())
        p.restore()


class ThumbView(QListView):
    moved = Signal(list, int)
    files_dropped = Signal(list, int)

    def __init__(self, renderer: Renderer, model: PageModel, parent=None):
        super().__init__(parent)
        self.setModel(model)
        self.setItemDelegate(PageDelegate(renderer, self))
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setMinimumWidth(CELL.width() + 30)
        self._drop_at: int | None = None
        renderer.ready.connect(self.viewport().update)

    def rows(self) -> list[int]:
        return sorted(i.row() for i in self.selectionModel().selectedIndexes())

    def select(self, rows: list[int]) -> None:
        sel = self.selectionModel()
        sel.clear()
        for r in rows:
            sel.select(self.model().index(r), QItemSelectionModel.SelectionFlag.Select)
        if rows:
            current = self.model().index(rows[0])
            sel.setCurrentIndex(current, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.scrollTo(current)

    def startDrag(self, actions) -> None:
        rows = self.rows()
        if not rows:
            return
        mime = QMimeData()
        mime.setData(MIME, b"1")
        drag = QDrag(self)
        drag.setMimeData(mime)
        pix = self.grab_cell(rows[0])
        drag.setPixmap(pix)
        drag.exec(Qt.DropAction.MoveAction)

    def grab_cell(self, row: int):
        rect = self.visualRect(self.model().index(row)).intersected(self.viewport().rect())
        return self.viewport().grab(rect)

    def drop_position(self, pos) -> int:
        """Hueco entre páginas más cercano al cursor."""
        index = self.indexAt(pos)
        if index.isValid():
            return index.row() + (pos.x() > self.visualRect(index).center().x())
        # Fuera de las celdas: final de la fila sobre la que está el cursor.
        for row in range(self.model().rowCount()):
            r = self.visualRect(self.model().index(row))
            if r.top() > pos.y() or (r.bottom() >= pos.y() and r.left() > pos.x()):
                return row
        return self.model().rowCount()

    @staticmethod
    def file_paths(mime: QMimeData) -> list[str]:
        return [u.toLocalFile() for u in mime.urls()
                if u.isLocalFile() and u.toLocalFile().lower().endswith(OPENABLE)]

    def _accepts(self, event) -> bool:
        return (event.source() is self and event.mimeData().hasFormat(MIME)) or bool(self.file_paths(event.mimeData()))

    def dragEnterEvent(self, event) -> None:
        event.setAccepted(self._accepts(event))

    def dragMoveEvent(self, event) -> None:
        super().dragMoveEvent(event)  # desplazamiento automático en los bordes
        event.setAccepted(self._accepts(event))
        self._drop_at = self.drop_position(event.position().toPoint())
        self.viewport().update()

    def dragLeaveEvent(self, event) -> None:
        super().dragLeaveEvent(event)
        self._drop_at = None
        self.viewport().update()

    def dropEvent(self, event) -> None:
        at = self.drop_position(event.position().toPoint())
        self._drop_at = None
        self.setState(QAbstractItemView.State.NoState)
        self.viewport().update()
        event.acceptProposedAction()
        if event.source() is self:
            self.moved.emit(self.rows(), at)
        else:
            self.files_dropped.emit(self.file_paths(event.mimeData()), at)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        count = self.model().rowCount()
        if self._drop_at is None or not count:
            return
        after = self._drop_at >= count
        r = self.visualRect(self.model().index(count - 1 if after else self._drop_at))
        x = r.right() if after else r.left()
        p = QPainter(self.viewport())
        p.setPen(QPen(self.palette().highlight().color(), 4))
        p.drawLine(x, r.top() + 6, x, r.bottom() - 6)
