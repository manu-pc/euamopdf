from __future__ import annotations

import signal
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .window import MainWindow


def run(argv: list[str]) -> int:
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = QApplication(argv)
    app.setApplicationName("euamopdf")
    app.setApplicationDisplayName("euamopdf")
    app.setDesktopFileName("euamopdf")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.png"))))
    translator = QTranslator(app)  # botones estándar de Qt en español
    if translator.load(QLocale("es"), "qtbase", "_",
                       QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    window = MainWindow()
    window.show()
    if len(argv) > 1:
        window.open_files(argv[1:])
    return app.exec()


if __name__ == "__main__":
    sys.exit(run(sys.argv))
