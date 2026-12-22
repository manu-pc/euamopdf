"""Cola de render: atiende primero lo último pedido, que es lo que está a la vista."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap

from ..core import engine
from ..core.document import PageRef
from ..core.edits import PageInfo
from ..core.marks import PageMarks
from ..session import Session
from ..workers import Worker

Key = tuple  # (función, argumentos...)


class Renderer(QObject):
    ready = Signal()
    _done = Signal(object, object)

    def __init__(self, session: Session, max_bytes: int, parent: QObject | None = None):
        super().__init__(parent)
        self._session = session
        self._worker = Worker(session.folder)
        self._cache: OrderedDict[Key, QPixmap] = OrderedDict()
        self._bytes = 0
        self._max = max_bytes
        self._wanted: OrderedDict[Key, None] = OrderedDict()
        self._busy: Key | None = None
        self._failed: set[Key] = set()
        self._closed = False
        self._latest: dict[tuple, Key] = {}  # último dibujo de cada página
        self._infos: dict[tuple, PageInfo] = {}
        self._done.connect(self._finish)

    def get(self, ref: PageRef, scale: float, values: tuple = ()) -> QPixmap | None:
        """Pixmap si ya está; si no, lo encarga, avisará con `ready` y mientras tanto
        da el dibujo anterior de la página."""
        if ref.source is None and not ref.edits:
            return None
        key = self._key(ref, scale, values)
        return self._lookup(key) or self._cache.get(self._latest.get(key[1:4]))

    def get_info(self, ref: PageRef) -> PageInfo | None:
        """Texto, campos y notas de la página en su PDF de origen."""
        if ref.source is None:
            return PageInfo((), (), ())
        layer = next((e for e in ref.edits if e.kind == "ocr"), None)
        where = ref.source, ref.index, layer
        if where not in self._infos:
            self._ask(("info", *where))
        return self._infos.get(where)

    def field_names(self) -> set[str]:
        return {f.name for info in self._infos.values() for f in info.fields}

    def get_marks(self, ref: PageRef, marks: PageMarks, scale: float) -> QPixmap | None:
        """Capa transparente con numeración, encabezados y marca de agua."""
        return self._lookup(("marks", ref.view_size, marks, round(scale, 3))) if marks else None

    @staticmethod
    def _key(ref: PageRef, scale: float, values: tuple) -> Key:
        blank = ref.size if ref.source is None else None
        return ("page", ref.source, blank or ref.index, ref.rotation, round(scale, 3), ref.edits, values)

    def _lookup(self, key: Key) -> QPixmap | None:
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        self._ask(key)
        return None

    def _ask(self, key: Key) -> None:
        if key != self._busy and key not in self._failed:
            self._wanted[key] = None
            self._wanted.move_to_end(key)
            while len(self._wanted) > 200:
                self._wanted.popitem(last=False)
            QTimer.singleShot(0, self._next)

    def failed(self, ref: PageRef, scale: float, values: tuple = ()) -> bool:
        return self._key(ref, scale, values) in self._failed

    def _next(self) -> None:
        if self._busy or not self._wanted or self._closed:
            return
        key, _ = self._wanted.popitem()
        self._busy = key
        if key[0] == "info":
            future = self._worker.submit(engine.page_info, self._session.sources[key[1]], *key[2:])
        elif key[0] == "page" and key[1] is None:
            future = self._worker.submit(engine.render_blank, *key[2:6])
        elif key[0] == "page":
            future = self._worker.submit(engine.render, self._session.sources[key[1]], *key[2:])
        else:
            future = self._worker.submit(engine.render_marks, *key[1:])
        future.add_done_callback(lambda f, k=key: self._closed or self._done.emit(k, f))

    def _finish(self, key: Key, future) -> None:
        self._busy = None
        try:
            result = future.result()
        except Exception:  # página ilegible o proceso caído: se marca y se sigue
            self._failed.add(key)
            result = None
        if result and key[0] == "info":
            self._infos[key[1:]] = result
        elif result:
            w, h, stride, data = result
            if key[0] == "page":
                self._latest[key[1:4]] = key
            fmt = QImage.Format.Format_RGB888 if key[0] == "page" else QImage.Format.Format_RGBA8888_Premultiplied
            pix = QPixmap.fromImage(QImage(data, w, h, stride, fmt))
            self._cache[key] = pix
            self._bytes += w * h * 4
            while self._bytes > self._max and len(self._cache) > 1:
                _, old = self._cache.popitem(last=False)
                self._bytes -= old.width() * old.height() * 4
        self.ready.emit()
        self._next()

    def close(self) -> None:
        self._closed = True
        self._worker.close()
