"""Panel de marcadores: navegar, añadir, renombrar, ordenar arrastrando y borrar."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from ..core.edits import Bookmark

ROLE = Qt.ItemDataRole.UserRole


class _Tree(QTreeWidget):
    dropped = Signal()

    def dropEvent(self, event) -> None:
        super().dropEvent(event)
        QTimer.singleShot(0, self.dropped.emit)  # cuando Qt haya terminado de mover


class BookmarkPanel(QWidget):
    edited = Signal(list)  # lista completa de Bookmark
    activated = Signal(object)  # página (origen, índice)
    add_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tree = _Tree()
        self.tree.setHeaderHidden(True)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed
                                  | QAbstractItemView.EditTrigger.DoubleClicked)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.itemClicked.connect(lambda item: self.activated.emit(item.data(0, ROLE)[0]))
        self.tree.itemChanged.connect(self._renamed)
        self.tree.dropped.connect(self._emit)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self.tree, self.delete,
                  context=Qt.ShortcutContext.WidgetShortcut)
        add = QPushButton(self.tr("Añadir"))
        add.setToolTip(self.tr("Marcador a la página que se está viendo"))
        add.clicked.connect(self.add_requested)
        delete = QPushButton(self.tr("Borrar"))
        delete.clicked.connect(self.delete)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(delete)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.tree)
        layout.addLayout(row)

    def show_bookmarks(self, bookmarks) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        parents: list[QTreeWidgetItem] = []
        for b in bookmarks:
            del parents[max(0, b.level - 1):]
            item = QTreeWidgetItem(parents[-1] if parents else self.tree, [b.title])
            item.setData(0, ROLE, (b.page, b.top))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            parents.append(item)
        self.tree.expandAll()
        self.tree.blockSignals(False)

    def bookmarks(self) -> list[Bookmark]:
        out: list[Bookmark] = []

        def walk(item: QTreeWidgetItem, level: int) -> None:
            for i in range(item.childCount()):
                child = item.child(i)
                page, top = child.data(0, ROLE)
                out.append(Bookmark(level, child.text(0), tuple(page), top))
                walk(child, level + 1)
        walk(self.tree.invisibleRootItem(), 1)
        return out

    def _emit(self) -> None:
        self.edited.emit(self.bookmarks())

    def _renamed(self, item: QTreeWidgetItem) -> None:
        if not item.text(0).strip():
            self.tree.blockSignals(True)
            item.setText(0, self.tr("Sin título"))
            self.tree.blockSignals(False)
        self._emit()

    def delete(self) -> None:
        items = self.tree.selectedItems()
        for item in items:  # los hijos de un marcador borrado suben a su nivel
            parent = item.parent() or self.tree.invisibleRootItem()
            at = parent.indexOfChild(item)
            children = item.takeChildren()
            parent.removeChild(item)
            parent.insertChildren(at, children)
        if items:
            self.tree.expandAll()
            self._emit()
