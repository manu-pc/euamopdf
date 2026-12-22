"""Punto de entrada. Se mantiene ligero: los procesos de trabajo vuelven a importarlo."""
import multiprocessing
import sys


def main() -> int:
    multiprocessing.freeze_support()
    from euamopdf.ui.app import run

    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
