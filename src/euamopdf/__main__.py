"""Punto de entrada. Se mantiene ligero: los procesos de trabajo vuelven a importarlo."""
import argparse
import multiprocessing
import os
import sys

from euamopdf import __version__


def main() -> int:
    if getattr(sys, "frozen", False):  # que LibreOffice, Tesseract... no usen las librerías empaquetadas
        original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if original:
            os.environ["LD_LIBRARY_PATH"] = original
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(prog="euamopdf", description="Editor de PDF sin conexión.")
    parser.add_argument("ficheros", nargs="*")
    parser.add_argument("--lote", metavar="RECETA.json", help="procesa los ficheros con una receta, sin abrir la ventana")
    parser.add_argument("--salida", metavar="CARPETA", default=".", help="dónde guardar los resultados del lote")
    parser.add_argument("--version", action="version", version=f"euamopdf {__version__}")
    parser.add_argument("--comprobar", action="store_true", help="prueba que todo funciona en este equipo")
    args = parser.parse_args()
    if args.comprobar:
        from euamopdf.core import selftest

        return 0 if selftest.run() else 1
    if args.lote:
        return _batch(args)
    from euamopdf.ui.app import run

    return run([sys.argv[0], *args.ficheros])


def _batch(args) -> int:
    from pathlib import Path

    from euamopdf.core import batch
    from euamopdf.core.engine import PdfError

    try:
        recipe = batch.load(Path(args.lote).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, PdfError) as e:
        print(e, file=sys.stderr)
        return 2
    failed = 0
    for path in args.ficheros:
        (one,) = batch.run([path], recipe, args.salida)
        if one.error:
            failed += 1
            print(f"{path}: {one.error}", file=sys.stderr)
        else:
            print(f"{path} -> {', '.join(one.files)}" + (f" ({one.notes})" if one.notes else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
