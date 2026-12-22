"""Avance de la tarea en curso, compartido entre el proceso de trabajo y la ventana."""
_shared = None


def attach(shared) -> None:
    global _shared
    _shared = shared


def report(done: int, total: int) -> None:
    if _shared is not None:
        _shared[0], _shared[1] = done, total
