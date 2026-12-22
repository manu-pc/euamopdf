"""Orígenes abiertos. Trabaja sobre copias privadas para que guardar encima del
original, o que otro programa lo modifique, no afecte a lo que está abierto."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from .core.document import PageRef, Source
from .core.engine import Info


def _remove_orphans() -> None:
    """Borra las copias que dejó una sesión anterior si terminó de golpe."""
    for folder in Path(tempfile.gettempdir()).glob("euamopdf-*-*"):
        pid = folder.name.split("-")[1]
        try:
            if not pid.isdigit() or folder.is_symlink() or folder.stat().st_uid != os.getuid():
                continue
            os.kill(int(pid), 0)  # sigue en marcha
        except ProcessLookupError:
            shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass


class Session:
    def __init__(self) -> None:
        _remove_orphans()
        self._dir = tempfile.TemporaryDirectory(prefix=f"euamopdf-{os.getpid()}-")  # permisos 0700
        self.sources: dict[int, Source] = {}
        self.infos: dict[int, Info] = {}
        self._next = 0

    @property
    def folder(self) -> str:
        return self._dir.name

    def new_path(self, ext: str) -> str:
        self._next += 1
        return os.path.join(self._dir.name, f"{self._next}{ext}")

    def copy(self, path: str) -> str:
        dest = self.new_path(Path(path).suffix.lower())
        shutil.copyfile(path, dest)
        return dest

    def add(self, copy: str, name: str, password: str, info: Info) -> list[PageRef]:
        sid = self._next
        self.sources[sid] = Source(sid, copy, name, password)
        self.infos[sid] = info
        return [PageRef(sid, i, size) for i, size in enumerate(info.sizes)]

    def close(self) -> None:
        self._dir.cleanup()
