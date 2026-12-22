"""Procesos aparte para el motor PDF: no bloquean la ventana, se pueden cancelar
y, si un PDF corrupto los tumba, la aplicación sigue abierta."""
from __future__ import annotations

import ctypes
import multiprocessing
import os
import signal
import sys
import tempfile
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from .core import progress


def _init(shared, tempdir: str) -> None:
    os.setsid()  # grupo propio: cancelar mata también a LibreOffice
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if sys.platform == "linux":  # morir si muere la aplicación
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)
    tempfile.tempdir = tempdir  # los intermedios se borran con la sesión
    progress.attach(shared)


class Worker:
    def __init__(self, tempdir: str) -> None:
        self._pool: ProcessPoolExecutor | None = None
        self._context = multiprocessing.get_context("spawn")
        self._progress = self._context.Array("i", 2, lock=False)
        self._tempdir = tempdir

    def submit(self, fn, *args) -> Future:
        self._progress[0] = self._progress[1] = 0
        for _ in range(2):
            if self._pool is None:
                self._pool = ProcessPoolExecutor(1, mp_context=self._context, initializer=_init,
                                                 initargs=(self._progress, self._tempdir))
            try:
                return self._pool.submit(fn, *args)
            except BrokenProcessPool:
                self._pool.shutdown(wait=False)
                self._pool = None
        raise RuntimeError("No se puede iniciar el proceso de trabajo.")

    def progress(self) -> tuple[int, int]:
        return self._progress[0], self._progress[1]

    def pids(self) -> list[int]:
        return list(self._pool._processes or ()) if self._pool else []

    def kill(self) -> None:
        """Interrumpe la tarea en curso; su Future termina con BrokenProcessPool."""
        for pid in self.pids():
            for kill in (os.killpg, os.kill):
                try:
                    kill(pid, signal.SIGKILL)
                    break
                except ProcessLookupError:
                    pass

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
