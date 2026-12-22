"""Avance de la tarea en curso, compartido entre el proceso de trabajo y la ventana."""
from collections.abc import Iterator
from contextlib import contextmanager

_shared = None
_part: tuple[int, int] | None = None


def attach(shared) -> None:
    global _shared
    _shared = shared


def report(done: int, total: int) -> None:
    if _shared is None:
        return
    if _part:
        i, n = _part
        done, total = i * 1000 + 1000 * min(done, total) // max(total, 1), n * 1000
    _shared[0], _shared[1] = done, total


@contextmanager
def part(i: int, n: int) -> Iterator[None]:
    """Lo que se informe dentro cuenta como la parte `i` de `n`."""
    global _part
    before, _part = _part, (i, n)
    try:
        report(0, 1)
        yield
    finally:
        _part = before
