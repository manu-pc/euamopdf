"""Visor mínimo + modelo virtual de páginas; mide tiempos con 500 páginas."""
import pathlib, sys, time, pymupdf
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QListView
from PySide6.QtGui import QImage, QPixmap, QIcon
from PySide6.QtCore import QSize, QTimer
def qimg(page, zoom):
    p = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    return QImage(p.samples, p.width, p.height, p.stride, QImage.Format.Format_RGB888).copy()
if __name__ == "__main__":
    path = sys.argv[1]; app = QApplication(sys.argv[:1])
    t = time.time(); doc = pymupdf.open(path); print(f"abrir {len(doc)} pág: {(time.time()-t)*1e3:.0f} ms")
    t = time.time(); th = [qimg(p, .2) for p in doc]; print(f"miniaturas: {(time.time()-t)*1e3/len(doc):.1f} ms/pág")
    t = time.time(); qimg(doc[0], 2); print(f"página a 144 dpi: {(time.time()-t)*1e3:.0f} ms")
    w = QListWidget(); w.setViewMode(QListView.ViewMode.IconMode); w.setIconSize(QSize(120, 170)); w.resize(900, 620); w.setWindowTitle("Prueba")
    for i, im in enumerate(th[:60]): w.addItem(QListWidgetItem(QIcon(QPixmap.fromImage(im)), str(i+1)))
    w.show()
    if len(sys.argv) > 2:
        QTimer.singleShot(500, lambda: (w.grab().save(sys.argv[2]), app.quit()))
        app.exec()
        order = list(range(len(doc)))[::-1]; t = time.time(); new = pymupdf.open(path); new.select(order)
        new.ez_save(sys.argv[2] + ".pdf"); print(f"reordenar y guardar: {time.time()-t:.1f} s; última primero:", new[0].get_text().strip().splitlines()[-1] if new[0].get_text() else "?")
    else: app.exec()
