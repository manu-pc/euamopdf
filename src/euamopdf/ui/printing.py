"""Imprimir: cada página se dibuja como imagen, ajustada a la zona imprimible."""
from __future__ import annotations

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter, QTransform
from PySide6.QtPrintSupport import QAbstractPrintDialog, QPrintDialog, QPrinter

MAX_DPI = 300


def ask(title: str, name: str, count: int, current: int, selected: list[int], parent) -> tuple[QPrinter, list[int]] | None:
    """Impresora elegida y filas que imprimir."""
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setDocName(name)
    dialog = QPrintDialog(printer, parent)
    dialog.setWindowTitle(title)
    Option = QAbstractPrintDialog.PrintDialogOption
    dialog.setOption(Option.PrintPageRange)
    dialog.setOption(Option.PrintCurrentPage)
    dialog.setOption(Option.PrintSelection, bool(selected))
    dialog.setMinMax(1, count)
    if not dialog.exec():
        return None
    Range = QPrinter.PrintRange
    rows = {Range.CurrentPage: [current], Range.Selection: selected,
            Range.PageRange: list(range(max(1, printer.fromPage()) - 1, min(count, printer.toPage() or count)))
            }.get(printer.printRange(), list(range(count)))
    if printer.printRange() == Range.PageRange:  # ya se ha aplicado: que no lo aplique otra vez el sistema
        printer.setPrintRange(Range.AllPages)
        printer.setFromTo(0, 0)
    if printer.pageOrder() == QPrinter.PageOrder.LastPageFirst:
        rows.reverse()
    return printer, rows


def resolution(printer: QPrinter) -> int:
    return min(MAX_DPI, printer.resolution())


def paint(printer: QPrinter, pictures: list[str], dpi: int) -> bool:
    painter = QPainter()
    if not painter.begin(printer):
        return False
    try:
        for n, path in enumerate(pictures):
            if n and not printer.newPage():
                return False
            image = QImage(path)
            area = QRectF(0, 0, printer.pageRect(QPrinter.Unit.DevicePixel).width(),
                          printer.pageRect(QPrinter.Unit.DevicePixel).height())
            if (image.width() > image.height()) != (area.width() > area.height()):
                image = image.transformed(QTransform().rotate(90))
            k = min(printer.resolution() / dpi, area.width() / image.width(), area.height() / image.height())
            w, h = image.width() * k, image.height() * k
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(QRectF((area.width() - w) / 2, (area.height() - h) / 2, w, h), image)
    finally:
        painter.end()
    return printer.printerState() != QPrinter.PrinterState.Error
