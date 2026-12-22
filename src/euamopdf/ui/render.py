"""Cola de render: atiende primero lo último pedido, que es lo que está a la vista."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap

from ..core import engine
from ..core.document import PageRef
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
        self._done.connect(self._finish)

    def get(self, ref: PageRef, scale: float) -> QPixmap | None:
        """Pixmap si ya está; si no, lo encarga y avisará con `ready`."""
        if ref.source is None:
            return None
        return self._lookup(self._key(ref, scale))

    def get_marks(self, ref: PageRef, marks: PageMarks, scale: float) -> QPixmap | None:
        """Capa transparente con numeración, encabezados y marca de agua."""
        return self._lookup(("marks", ref.view_size, marks, round(scale, 3))) if marks else None

    @staticmethod
    def _key(ref: PageRef, scale: float) -> Key:
        return ("page", ref.source, ref.index, ref.rotation, round(scale, 3))

    def _lookup(self, key: Key) -> QPixmap | None:
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        if key != self._busy and key not in self._failed:
            self._wanted[key] = None
            self._wanted.move_to_end(key)
            while len(self._wanted) > 200:
                self._wanted.popitem(last=False)
            QTimer.singleShot(0, self._next)
        return None

    def failed(self, ref: PageRef, scale: float) -> bool:
        return self._key(ref, scale) in self._failed

    def _next(self) -> None:
        if self._busy or not self._wanted or self._closed:
            return
        key, _ = self._wanted.popitem()
        self._busy = key
        if key[0] == "page":
            future = self._worker.submit(engine.render, self._session.sources[key[1]], *key[2:])
        else:
            future = self._worker.submit(engine.render_marks, *key[1:])
        future.add_done_callback(lambda f, k=key: self._closed or self._done.emit(k, f))

    def _finish(self, key: Key, future) -> None:
        self._busy = None
        try:
            w, h, stride, data = future.result()
        except Exception:  # página ilegible o proceso caído: se marca y se sigue
            self._failed.add(key)
        else:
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
