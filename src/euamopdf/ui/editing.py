"""Interacción sobre las páginas del visor: seleccionar texto, anotar y rellenar."""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QComboBox, QInputDialog, QLineEdit, QMenu, QPlainTextEdit, QWidget

from ..core import engine
from ..core.edits import (NOTE_SIZE, TEXT_MARKS, Edit, Field, Link, PageInfo, from_screen, line_rects, select_words,
                          to_screen, turn_rect, words_text)
from .dialogs import LinkDialog

SELECT = "select"
AREA = (*TEXT_MARKS, "redact", "link", "field")  # se aplican a palabras o a un rectángulo
PICTURES = ("image", "reimage")
SIZABLE = (*PICTURES, "field")
HANDLE = 9
INK_WIDTH = 2.0


class Editor(QObject):
    changed = Signal()  # el documento ha cambiado sin cambiar sus páginas
    selection_changed = Signal()
    tool_finished = Signal()  # volver a la herramienta de selección
    text_changed = Signal(int, object)  # página y línea reescrita
    follow = Signal(str, int)  # dirección o fila de la página enlazada
    image_action = Signal(str)  # "replace" o "save", sobre la imagen seleccionada

    def __init__(self, viewer):
        super().__init__(viewer)
        self.viewer = viewer
        self.tool = SELECT
        self.colors = {"highlight": "#ffe000", "underline": "#0060ff", "strikeout": "#e00000", "note": "#ffcc00",
                       "text": "#000000", "ink": "#0000a0"}
        self.text_size = 12.0
        self.image: tuple[str, float] | None = None  # firma por colocar: ruta y proporción ancho/alto
        self.selected: tuple[int, int] | None = None  # página, anotación
        self.virtual: Edit | None = None  # imagen del PDF señalada pero aún sin cambiar; índice -1
        self.words: tuple[int, list[int]] | None = None  # página, palabras seleccionadas
        self._press: tuple[int, tuple[float, float]] | None = None
        self._last: tuple[float, float] | None = None
        self._resizing = False
        self._stroke: list[tuple[float, float]] = []
        self._widget: QWidget | None = None
        self._commit = None

    # --- estado ---------------------------------------------------------------
    @property
    def document(self):
        return self.viewer.document

    def set_tool(self, tool: str) -> None:
        self.finish()
        chosen = self.words
        self.tool = tool
        if tool in AREA and tool != "field" and chosen:  # con texto ya seleccionado, se marca directamente
            self._mark_words(*chosen)
            self.tool_finished.emit()
        keep = self.selected if tool == SELECT else None  # lo recién colocado queda listo para ajustar
        self.clear()
        if keep:
            self.selected = keep
            self.selection_changed.emit()
        self.viewer.viewport().setCursor(self._cursor())

    def _cursor(self):
        S = Qt.CursorShape
        return {SELECT: S.ArrowCursor, "text": S.IBeamCursor, "edit": S.ArrowCursor, **dict.fromkeys(TEXT_MARKS, S.IBeamCursor)}.get(
            self.tool, S.CrossCursor)

    def clear(self) -> None:
        self.selected = self.words = self._press = self._last = self.virtual = None
        self._stroke = []
        self._resizing = False
        self.selection_changed.emit()
        self.viewer.viewport().update()

    def _touch(self) -> None:
        self.changed.emit()
        self.selection_changed.emit()

    def info(self, row: int) -> PageInfo | None:
        return self.viewer.renderer.get_info(self.document.pages[row])

    def selected_edit(self) -> Edit | None:
        if self.selected:
            row, i = self.selected
            if i == -1:
                return self.virtual
            if row < len(self.document.pages) and i < len(self.document.pages[row].edits):
                return self.document.pages[row].edits[i]
            self.selected = None
        return None

    def selected_text(self) -> str:
        if not self.words or self.words[0] >= len(self.document.pages):
            return ""
        info = self.info(self.words[0])
        return words_text(info.words, self.words[1]) if info else ""

    def copy(self) -> None:
        if text := self.selected_text():
            QApplication.clipboard().setText(text)

    def delete(self) -> None:
        """Borra lo seleccionado. Quitar un cambio de texto o una censura restaura el original."""
        edit = self.selected_edit()
        if not edit:
            return
        self._store(replace(edit, rects=(), path="") if edit.kind == "reimage" else None)
        self.selected = None
        self._touch()

    def _store(self, edit: Edit | None) -> None:
        """Guarda el cambio de la anotación o imagen seleccionada."""
        row, i = self.selected
        if i == -1:
            self.virtual = None
            self.selected = row, self.document.add_edit(row, edit, self.tr("cambiar imagen"))
        else:
            self.document.change_edit(row, i, edit)

    def recolor(self, color: str) -> None:
        """Cambia el color de la herramienta activa o de la anotación seleccionada."""
        edit = self.selected_edit()
        kind = edit.kind if edit else self.tool
        if kind in self.colors:
            self.colors[kind] = color
        if edit and edit.kind in self.colors:
            self.document.change_edit(*self.selected, replace(edit, color=color))
            self._touch()

    def resize_text(self, size: float) -> None:
        self.text_size = size
        edit = self.selected_edit()
        if edit and edit.kind == "text" and edit.size != size:
            ref = self.document.pages[self.selected[0]]
            x, y = turn_rect(to_screen, ref.size, edit.turn, edit.rects[0])[:2]
            self.document.change_edit(*self.selected, self._text_edit(ref, edit.turn, x, y, edit.text, size, edit.color))
            self._touch()

    def current_color(self) -> str | None:
        edit = self.selected_edit()
        return edit.color if edit and edit.kind in self.colors else self.colors.get(self.tool)

    # --- coordenadas ------------------------------------------------------------
    def _view_rect(self, row: int, r) -> QRectF:
        ref = self.document.pages[row]
        a, b, c, d = turn_rect(to_screen, ref.size, ref.rotation, r)
        page, k = self.viewer.page_rect(row), self.viewer.scale
        return QRectF(page.x() + a * k, page.y() + b * k, (c - a) * k, (d - b) * k)

    def _screen(self, row: int, pos: QPointF) -> tuple[float, float]:
        """Punto en la página tal como se ve, dentro de sus límites."""
        page, k = self.viewer.page_rect(row), self.viewer.scale
        w, h = self.document.pages[row].view_size
        return min(max((pos.x() - page.x()) / k, 0), w), min(max((pos.y() - page.y()) / k, 0), h)

    def _source(self, row: int, pos: QPointF) -> tuple[float, float]:
        ref = self.document.pages[row]
        return from_screen(ref.size, ref.rotation, self._screen(row, pos))

    def _hit(self, row: int, p) -> int | None:
        margin = 3 / self.viewer.scale
        for i, e in reversed(list(enumerate(self.document.pages[row].edits))):
            if not e.visible:
                continue
            for r in e.rects or (e.box,):
                if r[0] - margin <= p[0] <= r[2] + margin and r[1] - margin <= p[1] <= r[3] + margin:
                    return i
        return None

    def _field_at(self, row: int, p) -> int | None:
        info = self.info(row)
        for i, f in enumerate(info.fields if info else ()):
            if f.rect[0] <= p[0] <= f.rect[2] and f.rect[1] <= p[1] <= f.rect[3]:
                return i
        return None

    def _on_handle(self, pos: QPointF) -> bool:
        edit = self.selected_edit()
        if not edit or edit.kind not in SIZABLE:
            return False
        corner = self._view_rect(self.selected[0], edit.box).bottomRight()
        return (pos - corner).manhattanLength() <= 2 * HANDLE

    # --- ratón ----------------------------------------------------------------------
    def press(self, pos: QPointF, ctrl: bool = False) -> None:
        self.finish()
        row = self.viewer.row_at(pos)
        if row is None:
            self.clear()
            return
        p = self._source(row, pos)
        if self.tool in (SELECT, "edit"):
            if ctrl and (link := self.link_at(row, p)):
                self.follow.emit(link.uri, link.page)
                return
            if self._on_handle(pos):
                self._resizing = True
                self._press, self._last = (self.selected[0], p), p
                return
            hit, field = self._hit(row, p), self._field_at(row, p)
            self.clear()
            if hit is not None:
                self.selected = row, hit
                if self.tool == "edit" and self.selected_edit().kind == "retext":
                    self._rewrite(row, i=hit)
                    return
            elif self.tool == "edit":
                if not self._pick(row, p):
                    return
            elif field is not None:
                self.open_field(row, field)
                return
            self._press = row, p
            self.selection_changed.emit()
        elif self.tool == "text":
            self._write(row, *self._screen(row, pos))
        elif self.tool == "note":
            text, ok = QInputDialog.getMultiLineText(self.viewer, self.tr("Nota"), self.tr("Texto de la nota:"))
            if ok and text.strip():
                self._add(row, Edit("note", ((p[0], p[1], p[0] + NOTE_SIZE, p[1] + NOTE_SIZE),),
                                    self.colors["note"], text.strip()), self.tr("nota"))
            self.tool_finished.emit()
        elif self.tool == "image" and self.image:
            self._place_image(row, *self._screen(row, pos))
            self.tool_finished.emit()
        else:
            if self.tool == "link" and (link := self.link_at(row, p)):
                self.edit_link(row, link)
                return
            self._press, self._last = (row, p), p
            self._stroke = [p]
            info = self.info(row)
            # Censurar o enlazar una zona libre: solo se eligen palabras si se empieza sobre una.
            self._free = self.tool == "field" or self.tool in ("redact", "link") and not any(
                w[0] <= p[0] <= w[2] and w[1] <= p[1] <= w[3] for w in (info.words if info else ()))

    def move(self, pos: QPointF) -> None:
        if not self._press:
            return
        row, start = self._press
        if row >= len(self.document.pages):
            return self.clear()
        self._last = p = self._source(row, pos)
        if self.tool == "ink":
            if abs(p[0] - self._stroke[-1][0]) + abs(p[1] - self._stroke[-1][1]) > 0.7:
                self._stroke.append(p)
        elif not self.selected and not (self.tool in AREA and self._free):
            info = self.info(row)
            self.words = (row, select_words(info.words, start, p)) if info and info.words else None
        self.viewer.viewport().update()

    def release(self) -> None:
        if not self._press:
            return
        (row, start), end = self._press, self._last
        tool, edit = self.tool, self.selected_edit()
        moved = end is not None and abs(end[0] - start[0]) + abs(end[1] - start[1]) > 2
        words, stroke, resizing = self.words, self._stroke, self._resizing
        self._press = self._last = None
        self._stroke, self._resizing = [], False
        if tool == "ink":
            self._add(row, Edit("ink", color=self.colors["ink"], size=INK_WIDTH, strokes=(tuple(stroke),)),
                      self.tr("dibujo"))
        elif tool in AREA and moved:
            if words:
                self._mark_words(*words)
            else:  # página sin texto, p. ej. escaneada: se marca el rectángulo
                box = (min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0]), max(start[1], end[1]))
                if box[2] - box[0] > 3 and box[3] - box[1] > 3:
                    self._mark(row, (box,))
            self.words = None
        elif edit and moved and edit.movable:
            new = (replace(edit, rects=(self._resized(row, edit, end),)) if resizing
                   else edit.moved(end[0] - start[0], end[1] - start[1]))
            self._store(new)
            self._touch()
        self.selection_changed.emit()
        self.viewer.viewport().update()

    def double_click(self, pos: QPointF) -> None:
        edit = self.selected_edit()
        if self.tool != SELECT or not edit:
            return
        if edit.kind == "retext":
            self._press = None
            self._rewrite(self.selected[0], i=self.selected[1])
            return
        if edit.kind == "link":
            self._press = None
            self.edit_link(self.selected[0], self.link_at(self.selected[0], edit.rects[0][:2]))
            return
        self._press = None
        row, i = self.selected
        if edit.kind == "field":
            if new := self._ask_field(edit.field):
                self.document.change_edit(row, i, replace(edit, field=new))
                self._touch()
            return
        if edit.kind == "note":
            text, ok = QInputDialog.getMultiLineText(self.viewer, self.tr("Nota"), self.tr("Texto de la nota:"), edit.text)
            if ok and text.strip():
                self.document.change_edit(row, i, replace(edit, text=text.strip()))
                self._touch()
        elif edit.kind == "text" and edit.turn == self.document.pages[row].rotation:
            x, y = turn_rect(to_screen, self.document.pages[row].size, edit.turn, edit.rects[0])[:2]
            self._write(row, x, y, i)

    def tooltip(self, pos: QPointF) -> str:
        row = self.viewer.row_at(pos)
        if row is None:
            return ""
        p = self._source(row, pos)
        hit = self._hit(row, p)
        if hit is not None and self.document.pages[row].edits[hit].kind == "note":
            return self.document.pages[row].edits[hit].text
        info = self.info(row)
        for r, text in info.notes if info else ():
            if r[0] <= p[0] <= r[2] and r[1] <= p[1] <= r[3]:
                return text
        if link := self.link_at(row, p):
            where = link.uri or self.tr("Página {}").format(link.page + 1)
            return self.tr("{}\nCtrl+clic para abrir").format(where)
        return ""

    # --- contenido original: líneas e imágenes ------------------------------------------
    def _lines(self, row: int):
        """Líneas que aún no se han cambiado."""
        info = self.info(row)
        done = {e.rects[0] for e in self.document.pages[row].edits if e.kind == "retext"}
        return [x for x in (info.lines if info else ()) if x.rect not in done]

    def _images(self, row: int):
        info = self.info(row)
        done = {e.origin for e in self.document.pages[row].edits if e.kind == "reimage"}
        return [r for r in (info.images if info else ()) if r not in done]

    def _pick(self, row: int, p) -> bool:
        """Señala lo que hay en `p`. True si es una imagen, que se puede arrastrar."""
        inside = lambda r: r[0] <= p[0] <= r[2] and r[1] <= p[1] <= r[3]
        line = next((x for x in self._lines(row) if inside(x.rect)), None)
        if line:
            self._rewrite(row, line=line)
            return False
        images = sorted((r for r in self._images(row) if inside(r)), key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
        if not images:
            return False
        self.virtual = Edit("reimage", (images[0],), origin=images[0])
        self.selected = row, -1
        return True

    def _rewrite(self, row: int, line=None, i: int | None = None) -> None:
        """Cambiar una línea del PDF: `line`, o la ya cambiada que guarda la anotación `i`."""
        ref = self.document.pages[row]
        old = ref.edits[i] if i is not None else None
        rect, original, text = (old.rects[0], old.old, old.text) if old else (line.rect, line.text, line.text)
        self.clear()

        def store(new: str) -> None:
            if new == text:
                return
            edit = Edit("retext", (rect,), text=new, old=original) if new != original else None
            self.document.replace_edits(row, i, (edit,) if edit else (), self.tr("cambiar texto"))
            self._touch()
            if edit and new:
                self.text_changed.emit(row, edit)
        if ref.rotation:
            new, ok = QInputDialog.getText(self.viewer, self.tr("Cambiar texto"), self.tr("Texto de la línea:"),
                                           QLineEdit.EchoMode.Normal, text)
            if ok:
                store(new)
            return
        self._field = None
        box = QLineEdit(text)
        size = line.size if line else (rect[3] - rect[1]) * 0.8
        box.setFont(self._font(size))
        box.setStyleSheet("color: black; background: #fffbe6; border: 1px solid #3080ff; padding: 0")
        area = self._view_rect(row, rect).adjusted(-3, -2, 3, 2)
        page = self.viewer.page_rect(row)
        area.setRight(max(area.right(), min(page.right(), area.left() + 260)))
        self._show(box, area, lambda: store(box.text()))

    def replace_image(self, path: str, ratio: float) -> None:
        """Pone otra imagen en el hueco de la seleccionada, sin deformarla."""
        edit = self.selected_edit()
        if not edit or edit.kind not in PICTURES:
            return
        ref = self.document.pages[self.selected[0]]
        x0, y0, x1, y1 = turn_rect(to_screen, ref.size, ref.rotation, edit.rects[0])
        w = min(x1 - x0, (y1 - y0) * ratio)
        h, cx, cy = w / ratio, (x0 + x1) / 2, (y0 + y1) / 2
        box = turn_rect(from_screen, ref.size, ref.rotation, (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
        self._store(replace(edit, rects=(box,), path=path, turn=ref.rotation))
        self._touch()

    def context_menu(self, pos: QPointF, where) -> None:
        if self.tool not in (SELECT, "edit"):
            return
        row = self.viewer.row_at(pos)
        if row is None:
            return
        p = self._source(row, pos)
        hit = self._hit(row, p)
        self.finish()
        self.clear()
        if hit is not None:
            self.selected = row, hit
        elif self.tool == "edit" and not any(
                x.rect[0] <= p[0] <= x.rect[2] and x.rect[1] <= p[1] <= x.rect[3] for x in self._lines(row)):
            self._pick(row, p)
        edit = self.selected_edit()
        if not edit:
            return
        self.selection_changed.emit()
        self.viewer.viewport().update()
        menu = QMenu(self.viewer)
        if edit.kind in PICTURES:
            menu.addAction(self.tr("Sustituir imagen…"), lambda: self.image_action.emit("replace"))
        if edit.kind == "reimage":
            menu.addAction(self.tr("Guardar imagen original…"), lambda: self.image_action.emit("save"))
        restore = edit.kind in ("retext", "redact")
        menu.addAction(self.tr("Deshacer este cambio") if restore else self.tr("Eliminar"), self.delete)
        menu.popup(where)

    # --- enlaces -----------------------------------------------------------------------
    def _row_of(self, key) -> int:
        return next((n for n, r in enumerate(self.document.pages) if (r.source, r.index) == key), -1)

    def links(self, row: int) -> list[Link]:
        """Enlaces vigentes; `page` es ya la fila en este documento."""
        ref, info = self.document.pages[row], self.info(row)
        gone = {e.rects[0] for e in ref.edits if e.kind == "unlink"}
        own = [Link(r, e.text, self._row_of(e.page) if e.page else -1)
               for e in ref.edits if e.kind == "link" for r in e.rects]
        return own + [Link(x.rect, x.uri, -1 if x.uri else self._row_of((ref.source, x.page)))
                      for x in (info.links if info else ()) if x.rect not in gone]

    def link_at(self, row: int, p) -> Link | None:
        return next((x for x in self.links(row) if x.rect[0] <= p[0] <= x.rect[2] and x.rect[1] <= p[1] <= x.rect[3]
                     and (x.uri or x.page >= 0)), None)

    def _ask_link(self, link: Link | None) -> LinkDialog | None:
        dialog = LinkDialog(len(self.document.pages), link.uri if link else "", link.page if link else -1,
                            link is not None, self.viewer)
        return dialog if dialog.exec() else None

    def _link_edit(self, rects, dialog: LinkDialog) -> Edit:
        uri, page = dialog.value()
        ref = self.document.pages[page]
        return Edit("link", rects, text=uri, page=None if uri else (ref.source, ref.index))

    def edit_link(self, row: int, link: Link) -> None:
        dialog = self._ask_link(link)
        if not dialog:
            return
        own = next((i for i, e in enumerate(self.document.pages[row].edits)
                    if e.kind == "link" and link.rect in e.rects), None)
        rects = self.document.pages[row].edits[own].rects if own is not None else (link.rect,)
        new = [] if dialog.removed else [self._link_edit(rects, dialog)]
        if own is None:
            new.insert(0, Edit("unlink", (link.rect,)))
        self.document.replace_edits(row, own, new, self.tr("enlace"))
        self._touch()

    # --- crear anotaciones ------------------------------------------------------------
    def _add(self, row: int, edit: Edit, label: str) -> None:
        i = self.document.add_edit(row, edit, label)
        if edit.kind in ("text", "image", "note"):
            self.selected = row, i
        self._touch()

    def _mark_words(self, row: int, chosen: list[int]) -> None:
        info = self.info(row)
        if info and chosen:
            self._mark(row, line_rects(info.words, chosen))

    def _mark(self, row: int, rects) -> None:
        if self.tool == "link":
            if dialog := self._ask_link(None):
                self._add(row, self._link_edit(rects, dialog), self.tr("enlace"))
        elif self.tool == "field":
            taken = self._field_names()
            name = next(f"campo {n}" for n in range(1, 10000) if f"campo {n}" not in taken)
            if field := self._ask_field(Field(name, "text", (0.0,) * 4, "")):
                self._add(row, Edit("field", rects, field=field, turn=self.document.pages[row].rotation), self.tr("crear campo"))
        elif self.tool == "redact":
            self._add(row, Edit("redact", rects), self.tr("censurar"))
        else:
            self._add(row, Edit(self.tool, rects, self.colors[self.tool]), self.tr("marcar texto"))

    def _field_names(self) -> set[str]:
        """Nombres en uso, hasta donde se sabe: los de páginas aún sin ver se distinguen al guardar."""
        names = {e.field.name for r in self.document.pages for e in r.edits if e.kind == "field"}
        return names | self.viewer.renderer.field_names()

    def _ask_field(self, field: Field) -> Field | None:
        from .tools import FieldDialog  # tools usa el visor

        dialog = FieldDialog(field, self._field_names() - {field.name}, self.viewer)
        return dialog.value() if dialog.exec() else None

    @staticmethod
    def _text_edit(ref, turn: int, x: float, y: float, text: str, size: float, color: str) -> Edit:
        w, h = engine.text_size(text, size)
        return Edit("text", (turn_rect(from_screen, ref.size, turn, (x, y, x + w, y + h)),), color, text, size, turn)

    def _place_image(self, row: int, x: float, y: float) -> None:
        ref = self.document.pages[row]
        path, ratio = self.image
        w = min(ref.view_size[0] / 4, 160)
        h = w / ratio
        box = turn_rect(from_screen, ref.size, ref.rotation, (x - w / 2, y - h / 2, x + w / 2, y + h / 2))
        self._add(row, Edit("image", (box,), path=path, turn=ref.rotation), self.tr("firma"))

    def _resized(self, row: int, edit: Edit, corner) -> tuple:
        """Nueva caja con la esquina inferior derecha en `corner`, sin deformar."""
        ref = self.document.pages[row]
        x0, y0, x1, y1 = turn_rect(to_screen, ref.size, ref.rotation, edit.rects[0])
        cx, cy = to_screen(ref.size, ref.rotation, corner)
        if edit.kind == "field":
            return turn_rect(from_screen, ref.size, ref.rotation, (x0, y0, max(cx, x0 + 8), max(cy, y0 + 8)))
        k = max((cx - x0) / (x1 - x0), (cy - y0) / (y1 - y0), 12 / (x1 - x0))
        return turn_rect(from_screen, ref.size, ref.rotation, (x0, y0, x0 + (x1 - x0) * k, y0 + (y1 - y0) * k))

    # --- editores sobre la página ----------------------------------------------------
    def _show(self, widget: QWidget, rect: QRectF, commit) -> None:
        self._widget, self._commit = widget, commit
        widget.setParent(self.viewer.viewport())
        widget.setGeometry(rect.toRect())
        widget.installEventFilter(self)
        widget.show()
        widget.setFocus()

    def finish(self, accept: bool = True) -> None:
        """Cierra el editor abierto guardando lo escrito."""
        widget, commit = self._widget, self._commit
        if widget is None:
            return
        self._widget = self._commit = None
        widget.removeEventFilter(self)
        if accept:
            commit()
        widget.hide()
        widget.deleteLater()

    def eventFilter(self, widget, event) -> bool:
        if widget is not self._widget:
            return False
        if event.type() == QEvent.Type.FocusOut and event.reason() != Qt.FocusReason.PopupFocusReason:
            self.finish()
        elif event.type() == QEvent.Type.KeyPress:
            key, ctrl = event.key(), event.modifiers() & Qt.KeyboardModifier.ControlModifier
            if key == Qt.Key.Key_Escape:
                self.finish(False)
            elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and self._field:
                row, i = self._field
                self.finish()
                self._next_field(row, i, 1 if key == Qt.Key.Key_Tab else -1)
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (ctrl or not isinstance(widget, QPlainTextEdit)):
                self.finish()
            else:
                return False
            self.viewer.setFocus() if self._widget is None else None
            return True
        return False

    def _font(self, size: float) -> QFont:
        font = QFont("Helvetica")
        font.setStyleHint(QFont.StyleHint.SansSerif)
        font.setPixelSize(max(6, round(size * self.viewer.scale)))
        return font

    def _write(self, row: int, x: float, y: float, i: int | None = None) -> None:
        """Escribir texto en el punto (x, y) de la página vista, o cambiar el texto `i`."""
        ref = self.document.pages[row]
        old = ref.edits[i] if i is not None else None
        size, color = (old.size, old.color) if old else (self.text_size, self.colors["text"])
        self._field = None
        box = QPlainTextEdit(old.text if old else "")
        box.setFont(self._font(size))
        box.setStyleSheet(f"color: {color}; background: rgba(255, 255, 255, 235); border: 1px dashed #3080ff")
        box.document().setDocumentMargin(0)
        box.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        for bar in (box.setHorizontalScrollBarPolicy, box.setVerticalScrollBarPolicy):
            bar(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page, k = self.viewer.page_rect(row), self.viewer.scale
        metrics = QFontMetricsF(box.font())

        def fit() -> None:
            lines = box.toPlainText().split("\n")
            box.resize(round(max(metrics.horizontalAdvance(t) for t in lines) + 40),
                       round(metrics.lineSpacing() * len(lines) + 8))

        def commit() -> None:
            text = "\n".join(t.rstrip() for t in box.toPlainText().split("\n")).strip("\n")
            if old:
                new = self._text_edit(ref, ref.rotation, x, y, text, size, color) if text else None
                if new != old:
                    self.document.change_edit(row, i, new)
                    self._touch()
            elif text:
                self._add(row, self._text_edit(ref, ref.rotation, x, y, text, size, color), self.tr("texto"))
            if self.tool == "text":
                self.tool_finished.emit()
        box.textChanged.connect(fit)
        self._show(box, QRectF(page.x() + x * k - 1, page.y() + y * k - 1, 60, 20), commit)
        fit()

    # --- formularios ------------------------------------------------------------------
    _field: tuple[int, int] | None = None
    _free = False

    def value(self, row: int, field: Field) -> str:
        return dict(self.document.source_values(self.document.pages[row].source)).get(field.name, field.value)

    def _set_value(self, row: int, field: Field, value: str) -> None:
        if value != self.value(row, field):
            self.document.set_value(self.document.pages[row].source, field.name, value)
            self._touch()

    def open_field(self, row: int, i: int) -> None:
        field = self.info(row).fields[i]
        value = self.value(row, field)
        rect = self._view_rect(row, field.rect)
        if field.kind in ("check", "radio"):
            off = value == field.on and field.kind == "check"
            self._set_value(row, field, "Off" if off else field.on)
            return
        self._field = row, i
        if field.kind == "list" or (field.kind == "combo" and not field.editable):
            menu = QMenu(self.viewer)
            for v, label in (("", self.tr("(vacío)")), *field.choices):
                a = menu.addAction(label)
                a.setData(v)
                a.setCheckable(True)
                a.setChecked(value in (v, label))
            menu.setMinimumWidth(round(rect.width()))
            menu.triggered.connect(lambda a: self._set_value(row, field, a.data()))
            menu.popup(self.viewer.viewport().mapToGlobal(rect.bottomLeft().toPoint()))
            return
        size = min(12.0, max(6.0, (field.rect[3] - field.rect[1]) * 0.65))
        if field.kind == "combo":
            box = QComboBox(editable=True)
            box.addItems([label for _, label in field.choices])
            box.setCurrentText(dict(field.choices).get(value, value))
            back = {label: v for v, label in field.choices}
            read = lambda: back.get(box.currentText(), box.currentText())
        elif field.multiline:
            box = QPlainTextEdit(value)
            box.document().setDocumentMargin(1)
            read = box.toPlainText
        else:
            box = QLineEdit(value)
            if field.max_length:
                box.setMaxLength(field.max_length)
            if field.password:
                box.setEchoMode(QLineEdit.EchoMode.Password)
            box.selectAll()
            read = box.text
        box.setFont(self._font(size))
        box.setStyleSheet("color: black; background: #eef4ff; border: 1px solid #3080ff; padding: 0")
        self._show(box, rect, lambda: self._set_value(row, field, read()))

    def _next_field(self, row: int, i: int, step: int) -> None:
        """Siguiente campo donde se escribe, en esta página o en las contiguas ya vistas."""
        while 0 <= row < len(self.document.pages):
            info = self.info(row)
            fields = info.fields if info else ()
            i = (0 if step > 0 else len(fields) - 1) if i is None else i + step
            while 0 <= i < len(fields):
                if fields[i].kind == "text" or fields[i].editable:
                    self.viewer.reveal(self._view_rect(row, fields[i].rect))
                    self.open_field(row, i)
                    return
                i += step
            row, i = row + step, None

    # --- dibujo ---------------------------------------------------------------------------
    def paint(self, p: QPainter, row: int) -> None:
        blue = QColor("#3080ff")
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        info = self.info(row)
        if self.tool == SELECT and info:
            for f in info.fields:
                p.fillRect(self._view_rect(row, f.rect), QColor(48, 128, 255, 38))
        thin = QPen(QColor(48, 128, 255, 130), 1)
        if self.tool == "edit":
            p.setPen(thin)
            for r in (*(x.rect for x in self._lines(row)), *self._images(row)):
                p.drawRect(self._view_rect(row, r))
        elif self.tool == "link":
            p.setPen(thin)
            for link in self.links(row):
                p.fillRect(self._view_rect(row, link.rect), QColor(48, 128, 255, 38))
                p.drawRect(self._view_rect(row, link.rect))
        if self.words and self.words[0] == row and info:
            color = QColor(self.colors[self.tool]) if self.tool in TEXT_MARKS else QColor(blue)
            color.setAlpha(90)
            for r in line_rects(info.words, self.words[1]):
                p.fillRect(self._view_rect(row, r), color)
        elif self._press and self._press[0] == row and self._last and self.tool in AREA:
            (x0, y0), (x1, y1) = self._press[1], self._last
            p.setPen(QPen(blue, 1, Qt.PenStyle.DashLine))
            p.drawRect(self._view_rect(row, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))))
        if self._stroke and self.tool == "ink" and self._press[0] == row:
            ref, page, k = self.document.pages[row], self.viewer.page_rect(row), self.viewer.scale
            path = QPainterPath()
            for n, q in enumerate(self._stroke):
                x, y = to_screen(ref.size, ref.rotation, q)
                point = QPointF(page.x() + x * k, page.y() + y * k)
                path.lineTo(point) if n else path.moveTo(point)
            p.setPen(QPen(QColor(self.colors["ink"]), INK_WIDTH * k))
            p.drawPath(path)
        edit = self.selected_edit()
        if edit and self.selected[0] == row:
            box = edit.box
            if self._press and self._last:
                (sx, sy), (ex, ey) = self._press[1], self._last
                box = (self._resized(row, edit, self._last) if self._resizing
                       else edit.moved(ex - sx, ey - sy).box if edit.movable else box)
            rect = self._view_rect(row, box).adjusted(-2, -2, 2, 2)
            p.setPen(QPen(blue, 1.5, Qt.PenStyle.DashLine))
            p.drawRect(rect)
            if edit.kind in SIZABLE:
                p.fillRect(QRectF(rect.right() - HANDLE / 2, rect.bottom() - HANDLE / 2, HANDLE, HANDLE), blue)
        p.restore()
