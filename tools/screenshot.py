"""Render the app's two pages to PNG files (used to check the UI)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6 import QtCore, QtWidgets
from data2video import gui

out = sys.argv[1] if len(sys.argv) > 1 else "."
sample = sys.argv[2] if len(sys.argv) > 2 else None
app = QtWidgets.QApplication([])
app.setStyle("Fusion"); app.setStyleSheet(gui.QSS)
w = gui.Window(); w.show()
if sample:
    w.enc.set_file(sample)

def shoot():
    w.grab().save(os.path.join(out, "encode.png"))
    w.b_dec.click()
    QtCore.QTimer.singleShot(300, lambda: (w.grab().save(os.path.join(out, "decode.png")), app.quit()))

def wait():
    if w.enc.measuring is not None or w.enc.debounce.isActive():
        QtCore.QTimer.singleShot(300, wait)
    else:
        QtCore.QTimer.singleShot(200, shoot)

QtCore.QTimer.singleShot(800, wait)
app.exec()
