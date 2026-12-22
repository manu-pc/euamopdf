"""Tarea que no termina, para probar la cancelación."""
import time


def never_ends(folder):
    from euamopdf.core.engine import OutputFolder
    with OutputFolder(folder) as out:
        open(out.new("a", ".txt"), "w").close()
        time.sleep(60)
