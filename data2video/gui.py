"""Desktop app (PySide6)."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import threading
import time
import zlib
import lzma

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, Signal

from . import __version__, ffmpeg_io, presets
from .codec import Cancelled, decode_video, encode_file, make_plan
from .layout import Layout, Settings
from .package import COMPRESSION_LABELS, header_size
from .rs import N
from .simulate import measure_bitrate, survival_test

# ----------------------------------------------------------------------- style
BG = "#0e1014"
CARD = "#161920"
FIELD = "#1d212b"
LINE = "#262b37"
LINE_HI = "#363d4f"
TEXT = "#e7e9ee"
MUTED = "#8b93a7"
ACCENT = "#2dd4bf"     # your data
REPAIR = "#f5a524"     # repair data
OVER = "#3a4152"       # header, calibration, unused
GOOD, WARN, BAD = "#34d399", "#f5a524", "#f87171"

QSS = f"""
* {{ font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QWidget#root, QScrollArea, QWidget#scrollBody {{ background: {BG}; }}
QScrollArea {{ border: none; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 12px; }}
QLabel#title {{ font-size: 17pt; font-weight: 600; }}
QLabel#tagline {{ color: {MUTED}; }}
QLabel#section {{ color: {MUTED}; font-size: 8.5pt; font-weight: 600; letter-spacing: 1px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#value {{ font-variant-numeric: tabular-nums; }}
QLabel#big {{ font-size: 30pt; font-weight: 600; }}
QLabel#stat {{ font-size: 12pt; font-weight: 600; }}
QLabel#statLabel {{ color: {MUTED}; font-size: 8.5pt; }}
QComboBox {{ background: {FIELD}; border: 1px solid {LINE}; border-radius: 8px; padding: 5px 10px; min-height: 22px; }}
QComboBox:hover {{ border-color: {LINE_HI}; }}
QComboBox:disabled {{ color: {MUTED}; }}
QComboBox QAbstractItemView {{ background: {FIELD}; border: 1px solid {LINE_HI}; selection-background-color: #2a3242; outline: 0; padding: 4px; }}
QSlider {{ min-height: 22px; }}
QSlider::groove:horizontal {{ height: 6px; background: {LINE}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 3px; }}
QSlider::sub-page:horizontal:disabled {{ background: {OVER}; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 16px; height: 16px; margin: -5px 0; border-radius: 8px; }}
QSlider::handle:horizontal:disabled {{ background: {MUTED}; }}
QPushButton {{ background: {FIELD}; border: 1px solid {LINE}; border-radius: 8px; padding: 7px 14px; }}
QPushButton:hover {{ border-color: {LINE_HI}; }}
QPushButton:disabled {{ color: {MUTED}; }}
QPushButton#primary {{ background: {ACCENT}; color: #04211d; border: none; font-weight: 600; padding: 11px 16px; font-size: 10.5pt; }}
QPushButton#primary:hover {{ background: #5eead4; }}
QPushButton#primary:disabled {{ background: #1c3633; color: #4b6c68; }}
QPushButton#seg {{ background: transparent; border: none; border-radius: 7px; padding: 7px 16px; color: {MUTED}; font-weight: 600; }}
QPushButton#seg:checked {{ background: {FIELD}; color: {TEXT}; }}
QPushButton#link {{ background: transparent; border: none; color: {ACCENT}; padding: 0; }}
QFrame#segBox {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 9px; }}
QProgressBar {{ background: {FIELD}; border: none; border-radius: 4px; max-height: 8px; min-height: 8px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid {LINE_HI}; background: {FIELD}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: none; }}
QCheckBox:disabled {{ color: {MUTED}; }}
QToolTip {{ background: {FIELD}; color: {TEXT}; border: 1px solid {LINE_HI}; padding: 6px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE_HI}; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
"""

RESOLUTIONS = [(854, 480), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (7680, 4320)]
RES_LABEL = {480: "480p", 720: "720p", 1080: "1080p (Full HD)", 1440: "1440p (2K)", 2160: "2160p (4K)",
             4320: "4320p (8K)"}
FPS = [5, 6, 10, 12, 15, 24, 25, 30, 50, 60]
LEVELS = [1, 2, 3, 8]  # luma bits per slider position


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1000


def duration(sec: float) -> str:
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def reveal(path: str):
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


# --------------------------------------------------------------------- widgets
class Bar(QtWidgets.QWidget):
    """A rounded bar made of colored segments."""

    def __init__(self, height=10, parent=None):
        super().__init__(parent)
        self.segments: list[tuple[float, str]] = []
        self.setFixedHeight(height)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)

    def set(self, segments):
        self.segments = [(max(0.0, f), c) for f, c in segments]
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r = QtCore.QRectF(self.rect())
        rad = r.height() / 2
        clip = QtGui.QPainterPath()
        clip.addRoundedRect(r, rad, rad)
        p.setClipPath(clip)
        p.fillRect(r, QtGui.QColor(LINE))
        x = 0.0
        for frac, color in self.segments:
            w = r.width() * min(frac, 1 - x / max(r.width(), 1) if r.width() else 0)
            p.fillRect(QtCore.QRectF(x, 0, w, r.height()), QtGui.QColor(color))
            x += w


class DropZone(QtWidgets.QFrame):
    chosen = Signal(str)

    def __init__(self, prompt: str, filt: str, parent=None):
        super().__init__(parent)
        self.filt = filt
        self.prompt = prompt
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(92)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(2)
        self.main = QtWidgets.QLabel(prompt)
        self.main.setStyleSheet("font-size: 11.5pt; font-weight: 600;")
        self.sub = QtWidgets.QLabel("or click to choose")
        self.sub.setObjectName("muted")
        for w in (self.main, self.sub):
            w.setAlignment(Qt.AlignCenter)
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
            lay.addWidget(w)
        self._hover = False
        self.path = None

    def set_path(self, path: str | None, detail: str = ""):
        self.path = path
        if path:
            self.main.setText(os.path.basename(path))
            self.sub.setText(detail + "  ·  click to change")
        else:
            self.main.setText(self.prompt)
            self.sub.setText("or click to choose")
        self.update()

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r = QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(QtGui.QColor("#13161c" if not self._hover else "#171c22"))
        pen = QtGui.QPen(QtGui.QColor(ACCENT if (self._hover or self.path) else LINE_HI), 1.4)
        if not self.path:
            pen.setStyle(Qt.DashLine)
            pen.setDashPattern([5, 4])
        p.setPen(pen)
        p.drawRoundedRect(r, 12, 12)

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def mousePressEvent(self, e):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Choose a file", "", self.filt)
        if path:
            self.chosen.emit(path)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._hover = True
            self.update()

    def dragLeaveEvent(self, e):
        self._hover = False
        self.update()

    def dropEvent(self, e):
        self._hover = False
        urls = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if urls and os.path.isfile(urls[0]):
            self.chosen.emit(urls[0])


def card():
    f = QtWidgets.QFrame()
    f.setObjectName("card")
    return f


def section(text):
    lab = QtWidgets.QLabel(text.upper())
    lab.setObjectName("section")
    return lab


def muted(text="", wrap=True):
    lab = QtWidgets.QLabel(text)
    lab.setObjectName("muted")
    lab.setWordWrap(wrap)
    return lab


class SliderRow(QtWidgets.QWidget):
    changed = Signal()

    def __init__(self, title, lo, hi, fmt, tip="", parent=None):
        super().__init__(parent)
        self.fmt = fmt
        g = QtWidgets.QGridLayout(self)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(4)
        self.title = QtWidgets.QLabel(title)
        self.val = QtWidgets.QLabel()
        self.val.setObjectName("muted")
        self.val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.s = QtWidgets.QSlider(Qt.Horizontal)
        self.s.setRange(lo, hi)
        self.s.valueChanged.connect(self._ch)
        g.addWidget(self.title, 0, 0)
        g.addWidget(self.val, 0, 1)
        g.addWidget(self.s, 1, 0, 1, 2)
        if tip:
            self.setToolTip(tip)
        self._ch()

    def _ch(self):
        self.val.setText(self.fmt(self.s.value()))
        self.changed.emit()

    def value(self):
        return self.s.value()

    def set_value(self, v):
        self.s.setValue(v)

    def refresh(self):
        self.val.setText(self.fmt(self.s.value()))


class Stat(QtWidgets.QWidget):
    def __init__(self, label, parent=None):
        super().__init__(parent)
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(1)
        self.num = QtWidgets.QLabel("–")
        self.num.setObjectName("stat")
        lab = QtWidgets.QLabel(label)
        lab.setObjectName("statLabel")
        v.addWidget(self.num)
        v.addWidget(lab)

    def set(self, text):
        self.num.setText(text)


def rgba(hex_color, alpha):
    c = QtGui.QColor(hex_color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


class Chip(QtWidgets.QLabel):
    def set(self, text, color):
        self.setText(text)
        self.setStyleSheet(
            f"background: {rgba(color, 0.13)}; color: {color}; border: 1px solid {rgba(color, 0.4)}; border-radius: 10px;"
            "padding: 2px 10px; font-weight: 600; font-size: 9pt;"
        )


# ---------------------------------------------------------------------- worker
class Runner(QtCore.QThread):
    progressed = Signal(float, str)
    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn
        self.cancel = threading.Event()
        self._last = 0.0

    def _progress(self, frac, msg):
        now = time.monotonic()
        if now - self._last > 0.05 or frac >= 1.0:
            self._last = now
            self.progressed.emit(frac, msg)

    def run(self):
        try:
            self.finished_ok.emit(self.fn(self._progress, self.cancel))
        except (Cancelled, InterruptedError):
            self.failed.emit("Cancelled")
        except Exception as e:  # shown to the user
            self.failed.emit(str(e) or e.__class__.__name__)


# ------------------------------------------------------------------ encode tab
class EncodePage(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.file = None
        self.file_size = 0
        self.ratio_cache = {}
        self.rate_cache = {}
        self.measuring = None
        self.task = None
        self.test_task = None
        self._loading = False
        self._keep_status = False

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(18)

        # ---- left: settings
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QtWidgets.QWidget()
        body.setObjectName("scrollBody")
        left = QtWidgets.QVBoxLayout(body)
        left.setContentsMargins(0, 0, 8, 0)
        left.setSpacing(14)
        scroll.setWidget(body)
        outer.addWidget(scroll, 11)

        self.drop = DropZone("Drop any file here", "All files (*)")
        self.drop.chosen.connect(self.set_file)
        left.addWidget(self.drop)

        # preset
        pc = card()
        pl = QtWidgets.QVBoxLayout(pc)
        pl.setContentsMargins(18, 16, 18, 16)
        pl.setSpacing(8)
        pl.addWidget(section("Preset"))
        self.preset = QtWidgets.QComboBox()
        for key, (label, _, _) in presets.PRESETS.items():
            self.preset.addItem(label, key)
        self.preset.addItem("Custom", "custom")
        self.preset.currentIndexChanged.connect(self.apply_preset)
        pl.addWidget(self.preset)
        self.preset_note = muted()
        pl.addWidget(self.preset_note)
        left.addWidget(pc)

        # video
        vc = card()
        vg = QtWidgets.QGridLayout(vc)
        vg.setContentsMargins(18, 16, 18, 16)
        vg.setHorizontalSpacing(14)
        vg.setVerticalSpacing(10)
        vg.addWidget(section("Video"), 0, 0, 1, 2)
        self.fmt = QtWidgets.QComboBox()
        for f in ffmpeg_io.available_formats():
            self.fmt.addItem(f.label, f.key)
        self.res = QtWidgets.QComboBox()
        for w, h in RESOLUTIONS:
            self.res.addItem(f"{RES_LABEL[h]}  ·  {w}×{h}", f"{w}x{h}")
        self.fps = QtWidgets.QComboBox()
        for f in FPS:
            self.fps.addItem(f"{f} fps", f)
        self.quality = QtWidgets.QComboBox()
        for k, lab in ffmpeg_io.QUALITY_LABELS.items():
            self.quality.addItem(lab, k)
        rows = [("Format", self.fmt), ("Resolution", self.res), ("Frame rate", self.fps), ("Upload quality", self.quality)]
        for i, (lab, w) in enumerate(rows, start=1):
            vg.addWidget(QtWidgets.QLabel(lab), i, 0)
            vg.addWidget(w, i, 1)
        vg.setColumnStretch(1, 1)
        self.fmt_note = muted()
        vg.addWidget(self.fmt_note, len(rows) + 1, 0, 1, 2)
        left.addWidget(vc)

        # data layout
        dc = card()
        dl = QtWidgets.QVBoxLayout(dc)
        dl.setContentsMargins(18, 16, 18, 16)
        dl.setSpacing(12)
        dl.addWidget(section("Data layout"))
        self.block = SliderRow("Block size", 1, 16, lambda v: f"{v}×{v} px",
                               "Each block of pixels holds one symbol. Bigger blocks survive compression better.")
        self.levels = SliderRow("Brightness levels", 0, 3, self._levels_text,
                                "More gray levels pack more bits per block, but each step is smaller and easier to blur.")
        self.color = QtWidgets.QCheckBox("Use color  (+2 bits per block)")
        self.color.setToolTip("Adds one bit in each color channel. Video stores color at a quarter of the\n"
                              "brightness resolution and compresses it harder, so this rarely survives YouTube.")
        cr = QtWidgets.QHBoxLayout()
        cr.addWidget(QtWidgets.QLabel("Compress file first"))
        self.comp = QtWidgets.QComboBox()
        for k, lab in COMPRESSION_LABELS.items():
            self.comp.addItem(lab, k)
        cr.addStretch(1)
        cr.addWidget(self.comp)
        for w in (self.block, self.levels, self.color):
            dl.addWidget(w)
        dl.addLayout(cr)
        self.layout_note = muted()
        dl.addWidget(self.layout_note)
        left.addWidget(dc)

        # error correction
        ec = card()
        el = QtWidgets.QVBoxLayout(ec)
        el.setContentsMargins(18, 16, 18, 16)
        el.setSpacing(12)
        el.addWidget(section("Error correction"))
        self.nsym = SliderRow("Repair data", 0, 128, self._nsym_text,
                              "Reed-Solomon repair bytes added to every 255-byte block.")
        self.spread = SliderRow("Spread across", 1, 120, lambda v: f"{v} frame{'s' if v > 1 else ''}",
                                "Interleaves each block over this many frames, so a smeared patch or a dropped\n"
                                "frame costs many blocks one byte each instead of wiping out a few.")
        el.addWidget(self.nsym)
        el.addWidget(self.spread)
        self.ecc_note = muted()
        el.addWidget(self.ecc_note)
        left.addWidget(ec)
        left.addStretch(1)

        # ---- right: summary (scrolls on small screens; Create stays pinned below)
        right_col = QtWidgets.QVBoxLayout()
        right_col.setSpacing(14)
        outer.addLayout(right_col, 9)
        rscroll = QtWidgets.QScrollArea()
        rscroll.setWidgetResizable(True)
        rscroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rbody = QtWidgets.QWidget()
        rbody.setObjectName("scrollBody")
        right = QtWidgets.QVBoxLayout(rbody)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)
        rscroll.setWidget(rbody)
        right_col.addWidget(rscroll, 1)

        sc = card()
        sl = QtWidgets.QVBoxLayout(sc)
        sl.setContentsMargins(20, 18, 20, 20)
        sl.setSpacing(10)
        sl.addWidget(section("Efficiency"))
        er = QtWidgets.QHBoxLayout()
        self.eff_num = QtWidgets.QLabel("–")
        self.eff_num.setObjectName("big")
        er.addWidget(self.eff_num)
        er.addStretch(1)
        self.eff_side = muted("", wrap=True)
        self.eff_side.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.eff_side.setMaximumWidth(220)
        er.addWidget(self.eff_side)
        sl.addLayout(er)
        self.eff_bar = Bar(12)
        sl.addWidget(self.eff_bar)
        self.eff_caption = muted()
        sl.addWidget(self.eff_caption)

        sl.addSpacing(6)
        sl.addWidget(section("Where each frame's pixels go"))
        self.frame_bar = Bar(12)
        sl.addWidget(self.frame_bar)
        leg = QtWidgets.QHBoxLayout()
        self.leg = {}
        for key, color, text in (("data", ACCENT, "Your file"), ("repair", REPAIR, "Repair data"), ("over", OVER, "Sync and unused")):
            dot = QtWidgets.QLabel("●")
            dot.setStyleSheet(f"color: {color}; font-size: 9pt;")
            lab = muted(text, wrap=False)
            leg.addWidget(dot)
            leg.addWidget(lab)
            leg.addSpacing(8)
            self.leg[key] = lab
        leg.addStretch(1)
        sl.addLayout(leg)

        sl.addSpacing(6)
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(12)
        self.st_rate = Stat("file data per second")
        self.st_bitrate = Stat("video bitrate")
        self.st_len = Stat("video length")
        self.st_size = Stat("video size")
        self.st_frame = Stat("file data per frame")
        self.st_frames = Stat("frames")
        for i, w in enumerate((self.st_rate, self.st_bitrate, self.st_len, self.st_size, self.st_frame, self.st_frames)):
            grid.addWidget(w, i // 2, i % 2)
        sl.addLayout(grid)
        right.addWidget(sc)

        # survival test
        tc = card()
        tl = QtWidgets.QVBoxLayout(tc)
        tl.setContentsMargins(20, 16, 20, 18)
        tl.setSpacing(10)
        th = QtWidgets.QHBoxLayout()
        th.addWidget(section("YouTube survival test"))
        th.addStretch(1)
        self.chip = Chip()
        th.addWidget(self.chip)
        tl.addLayout(th)
        self.test_text = muted()
        tl.addWidget(self.test_text)
        self.test_bar = Bar(8)
        tl.addWidget(self.test_bar)
        tb = QtWidgets.QHBoxLayout()
        self.case = QtWidgets.QComboBox()
        self.case.addItem("Worst case bitrate", "worst")
        self.case.addItem("Typical bitrate", "typical")
        self.case.currentIndexChanged.connect(self.invalidate_test)
        self.test_btn = QtWidgets.QPushButton("Run test")
        self.test_btn.clicked.connect(self.run_test)
        tb.addWidget(self.case, 1)
        tb.addWidget(self.test_btn)
        tl.addLayout(tb)
        right.addWidget(tc)

        right.addStretch(1)

        # create
        self.go = QtWidgets.QPushButton("Create video")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.run_encode)
        right_col.addWidget(self.go)
        pr = QtWidgets.QHBoxLayout()
        self.prog = QtWidgets.QProgressBar()
        self.prog.setTextVisible(False)
        self.prog.setRange(0, 1000)
        self.cancel_btn = QtWidgets.QPushButton("Cancel")
        self.cancel_btn.setObjectName("link")
        self.cancel_btn.clicked.connect(self.cancel)
        pr.addWidget(self.prog, 1)
        pr.addWidget(self.cancel_btn)
        right_col.addLayout(pr)
        sr = QtWidgets.QHBoxLayout()
        self.status = muted("Choose a file to begin.")
        self.reveal_btn = QtWidgets.QPushButton("Show in folder")
        self.reveal_btn.setObjectName("link")
        self.reveal_btn.clicked.connect(lambda: reveal(self.last_output))
        sr.addWidget(self.status, 1)
        sr.addWidget(self.reveal_btn)
        right_col.addLayout(sr)
        self.prog.hide()
        self.cancel_btn.hide()
        self.reveal_btn.hide()
        self.last_output = None

        self.debounce = QtCore.QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(350)
        self.debounce.timeout.connect(self.measure)

        for w in (self.fmt, self.res, self.fps, self.quality, self.comp):
            w.currentIndexChanged.connect(self.changed)
        for w in (self.block, self.levels, self.nsym, self.spread):
            w.changed.connect(self.changed)
        self.color.toggled.connect(self.changed)

        self.apply_preset()

    # ------------------------------------------------------------- text helpers
    def _levels_text(self, pos):
        b = LEVELS[pos]
        if b == 8:
            return "raw bytes · 8 bits (lossless only)"
        return f"{1 << b} gray levels · {b} bit{'s' if b > 1 else ''}"

    def _nsym_text(self, v):
        if v == 0:
            return "none"
        return f"{v} per 255 bytes · {v / N * 100:.1f}%"

    # ------------------------------------------------------------------ settings
    def settings(self) -> Settings:
        w, h = map(int, self.res.currentData().split("x"))
        return Settings(
            width=w, height=h, fps=self.fps.currentData(), block=self.block.value(),
            luma_bits=LEVELS[self.levels.value()], color=self.color.isChecked(),
            nsym=self.nsym.value(), spread=self.spread.value(), fmt=self.fmt.currentData(),
            quality=self.quality.currentData(), compression=self.comp.currentData(),
        )

    def load(self, s: Settings):
        self._loading = True
        try:
            for combo, val in ((self.res, f"{s.width}x{s.height}"), (self.fps, s.fps), (self.fmt, s.fmt),
                               (self.quality, s.quality), (self.comp, s.compression)):
                i = combo.findData(val)
                if i >= 0:
                    combo.setCurrentIndex(i)
            self.block.set_value(s.block)
            self.levels.set_value(LEVELS.index(s.luma_bits))
            self.color.setChecked(s.color)
            self.nsym.set_value(s.nsym)
            self.spread.set_value(s.spread)
        finally:
            self._loading = False

    def apply_preset(self):
        key = self.preset.currentData()
        if key in presets.PRESETS:
            label, note, s = presets.PRESETS[key]
            if self.fmt.findData(s.fmt) < 0:
                s = s.with_(fmt=self.fmt.itemData(0))
            self.load(s)
            self.preset_note.setText(note)
        else:
            self.preset_note.setText("Your own mix. Run the survival test before trusting it with YouTube.")
        self.changed()

    def set_file(self, path):
        try:
            self.file_size = os.path.getsize(path)
        except OSError as e:
            self.status.setText(str(e))
            return
        self.file = path
        self.drop.set_path(path, human(self.file_size))
        self.changed()

    # ------------------------------------------------------------- live updates
    def _enforce(self):
        """Keep the controls consistent with each other."""
        f = ffmpeg_io.FORMAT_BY_KEY[self.fmt.currentData()]
        raw = LEVELS[self.levels.value()] == 8
        if raw and not f.lossless:
            self.levels.set_value(2)
            raw = False
        self.levels.s.setMaximum(3 if f.lossless else 2)
        if raw:
            self.block.set_value(1)
        self.block.setEnabled(not raw)
        if self.color.isChecked() and not raw and self.block.value() % 2:
            self.block.set_value(min(16, self.block.value() + 1))
        self.quality.setEnabled(bool(f.crf))
        self.fmt_note.setText(f.note)

    def changed(self):
        if self._loading:
            return
        self._loading = True
        try:
            self._enforce()
        finally:
            self._loading = False
        s = self.settings()
        key = presets.match(s)
        self.preset.blockSignals(True)
        self.preset.setCurrentIndex(self.preset.findData(key or "custom"))
        self.preset.blockSignals(False)
        if key:
            self.preset_note.setText(presets.PRESETS[key][1])
        else:
            self.preset_note.setText("Your own mix. Run the survival test before trusting it with YouTube.")
        self._keep_status = False
        self.update_summary()
        self.invalidate_test()
        self.debounce.start()

    def _layout(self):
        try:
            return Layout(self.settings()), None
        except ValueError as e:
            return None, str(e)

    def update_summary(self):
        s = self.settings()
        lay, err = self._layout()
        if lay is None:
            self.status.setText(err)
            self.go.setEnabled(False)
            return
        k = N - s.nsym
        ppf = lay.capacity * k // N
        data_area, over_area = lay.overhead()
        if lay.raw:
            data_area = (s.height - lay.y0) / s.height
            over_area = 1 - data_area
        self.frame_bar.set([(data_area * k / N, ACCENT), (data_area * s.nsym / N, REPAIR), (over_area, OVER)])
        self.leg["data"].setText(f"Your file {data_area * k / N * 100:.0f}%")
        self.leg["repair"].setText(f"Repair {data_area * s.nsym / N * 100:.0f}%")
        self.leg["over"].setText(f"Sync and unused {over_area * 100:.0f}%")
        self.st_frame.set(human(ppf))
        self.st_rate.set(human(ppf * s.fps) + "/s")

        # error correction explanation
        if s.nsym == 0:
            self.ecc_note.setText("No repair data: a single wrong bit ruins the file. Only safe with lossless formats.")
        else:
            per_drop = math.ceil(N / max(1, s.spread))
            drops = s.nsym // per_drop
            self.ecc_note.setText(
                f"Fixes up to {s.nsym // 2} bad bytes in every 255 ({s.nsym / 2 / N * 100:.1f}%). "
                + (f"Can also lose about {drops} whole frame{'s' if drops != 1 else ''} in every {s.spread}."
                   if drops else "Spread across more frames to survive dropped frames.")
            )
        notes = []
        if s.color and not lay.raw:
            notes.append("Color data is expensive to compress. In tests it fails YouTube where gray levels pass.")
        if lay.raw:
            notes.append("Raw mode: one byte in every pixel. Any lossy re-encode destroys it.")
        self.layout_note.setText(" ".join(notes))
        self.layout_note.setVisible(bool(notes))

        busy = self.task is not None
        self.go.setEnabled(bool(self.file) and not busy)
        self.test_btn.setEnabled(not busy and self.test_task is None and not lay.raw)
        if not busy and not self._keep_status:
            self.status.setText("Ready." if self.file else "Choose a file to begin.")
        self.update_estimates()

    def _rate_key(self, s):
        return (s.width, s.height, s.fps, s.block, s.luma_bits, s.color, s.fmt, s.quality)

    def _file_ratio(self, method):
        if not self.file or method == "none":
            return 1.0
        return self.ratio_cache.get((self.file, method))

    def update_estimates(self):
        s = self.settings()
        lay, err = self._layout()
        if lay is None:
            return
        rates = self.rate_cache.get(self._rate_key(s))
        ratio = self._file_ratio(s.compression)
        ppf = lay.capacity * (N - s.nsym) // N
        if rates is None:
            self.eff_num.setText("…")
            self.eff_caption.setText("Measuring a sample encode…")
            self.st_bitrate.set("…")
            self.st_size.set("…")
            self.eff_bar.set([])
        else:
            vbf = rates
            self.st_bitrate.set(f"{vbf * s.fps * 8 / 1e6:,.1f} Mbps")
        if not self.file:
            self.st_len.set("–")
            self.st_frames.set("–")
            if rates is not None:
                self.st_size.set("–")
                eff = ppf / rates
                self._show_eff(eff, "per second of video, before compression")
            return
        pkg = (ratio or 1.0) * self.file_size + header_size(os.path.basename(self.file))
        plan = make_plan(s, int(pkg), lay)
        self.st_len.set(duration(plan.seconds))
        self.st_frames.set(f"{plan.frames:,}")
        if rates is not None:
            size = plan.frames * rates
            self.st_size.set(human(size))
            note = "for this file"
            if ratio is None and s.compression != "none":
                note += " (checking how well it compresses…)"
            elif s.compression != "none" and ratio < 0.98:
                note += f", which compresses to {ratio * 100:.0f}%"
            self._show_eff(self.file_size / size, note)

    def _show_eff(self, eff, note):
        self.eff_num.setText(f"{eff * 100:.1f}%" if eff < 10 else f"{eff * 100:,.0f}%")
        self.eff_bar.set([(min(eff, 1.0), ACCENT)])
        if eff >= 1:
            self.eff_side.setText("The video is smaller than the file")
        else:
            self.eff_side.setText(f"The video is {1 / eff:,.1f}× the size of the file")
        self.eff_caption.setText(f"File bytes per byte of video, {note}.")

    # ---------------------------------------------------------------- measuring
    def measure(self):
        if self.measuring is not None:
            self.debounce.start()  # try again once the current one finishes
            return
        s = self.settings()
        lay, err = self._layout()
        if lay is None:
            return
        key = self._rate_key(s)
        need_rate = key not in self.rate_cache
        need_ratio = self.file and s.compression != "none" and (self.file, s.compression) not in self.ratio_cache
        if not need_rate and not need_ratio:
            return
        file = self.file

        def job(progress, cancel):
            out = {}
            if need_ratio:
                with open(file, "rb") as fh:
                    sample = fh.read(4_000_000)
                if sample:
                    c = zlib.compress(sample, 6) if s.compression == "zlib" else lzma.compress(sample, preset=6)
                    out["ratio"] = min(1.0, len(c) / len(sample))
                else:
                    out["ratio"] = 1.0
            if need_rate:
                out["rate"] = measure_bitrate(s, cancel=cancel).video_bytes_per_frame
            return out

        r = Runner(job, self)

        def done(res):
            if "rate" in res:
                self.rate_cache[key] = res["rate"]
            if "ratio" in res:
                self.ratio_cache[(file, s.compression)] = res["ratio"]
            self.measuring = None
            self.update_estimates()
            if self._rate_key(self.settings()) != key or (self.file, self.settings().compression) != (file, s.compression):
                self.debounce.start()

        def fail(msg):
            self.measuring = None
            self.eff_caption.setText(f"Couldn't measure: {msg}")

        r.finished_ok.connect(done)
        r.failed.connect(fail)
        self.measuring = r
        r.start()

    # ---------------------------------------------------------------- survival
    def invalidate_test(self):
        if self.test_task is not None:
            return
        self.chip.set("Not tested", MUTED)
        s = self.settings()
        try:
            lay = Layout(s)
        except ValueError:
            lay = None
        if lay is not None and lay.raw:
            self.test_text.setText("Lossless settings. YouTube would destroy this, so there's nothing to test.")
        else:
            rate = ffmpeg_io.youtube_kbps(s.height, s.fps, self.case.currentData())
            self.test_text.setText(
                f"Encodes two seconds of sample data, squeezes it under a {rate / 1000:g} Mbps cap the way "
                "YouTube's re-encode would, then decodes it and counts the damage."
            )
        self.test_bar.set([])

    def run_test(self):
        s = self.settings()
        case = self.case.currentData()
        r = Runner(lambda p, c: survival_test(s, seconds=2.0, case=case, progress=p, cancel=c), self)
        self.test_task = r
        self.test_btn.setEnabled(False)
        self.chip.set("Testing…", MUTED)

        def prog(f, msg):
            self.test_text.setText(msg + "…")
            self.test_bar.set([(f, OVER)])

        def done(rep):
            self.test_task = None
            used = min(rep.budget_used, 1.0)
            color = {"survives": GOOD, "risky": WARN, "fails": BAD}[rep.verdict]
            self.chip.set({"survives": "Survives", "risky": "Risky", "fails": "Fails"}[rep.verdict], color)
            self.test_bar.set([(used if rep.passed else 1.0, color)])
            if rep.passed:
                self.test_text.setText(
                    f"The worst-hit block used {used * 100:.0f}% of its repair budget at a "
                    f"{rep.youtube_kbps / 1000:g} Mbps cap. {rep.bytes_repaired:,} bytes were repaired."
                )
            else:
                self.test_text.setText(
                    f"Data was lost at a {rep.youtube_kbps / 1000:g} Mbps cap. Try bigger blocks, fewer gray levels, "
                    "no color, a lower frame rate or a higher resolution."
                )
            self.update_summary()

        def fail(msg):
            self.test_task = None
            self.chip.set("Error", BAD)
            self.test_text.setText(msg)
            self.update_summary()

        r.progressed.connect(prog)
        r.finished_ok.connect(done)
        r.failed.connect(fail)
        r.start()

    # ------------------------------------------------------------------ encode
    def run_encode(self):
        s = self.settings()
        ext = ffmpeg_io.FORMAT_BY_KEY[s.fmt].ext
        suggestion = os.path.splitext(self.file)[0] + "." + ext
        if os.path.abspath(suggestion) == os.path.abspath(self.file):
            suggestion = os.path.splitext(self.file)[0] + ".data2video." + ext
        out, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save video as", suggestion, f"Video (*.{ext})")
        if not out:
            return
        if not out.lower().endswith("." + ext):
            out += "." + ext
        src = self.file
        r = Runner(lambda p, c: encode_file(src, out, s, progress=p, cancel=c), self)
        self.task = r
        self._busy(True)

        def done(rep):
            self.task = None
            self._busy(False)
            self.last_output = rep.output
            self.reveal_btn.show()
            self._keep_status = True
            eff = rep.input_bytes / rep.video_bytes if rep.video_bytes else 0
            self.status.setText(
                f"Saved {os.path.basename(rep.output)}  ·  {rep.frames:,} frames, {duration(rep.seconds)}, "
                f"{human(rep.video_bytes)}  ·  {eff * 100:.1f}% efficient"
            )

        def fail(msg):
            self.task = None
            self._keep_status = True
            self._busy(False)
            self.status.setText(msg)

        r.progressed.connect(lambda f, m: (self.prog.setValue(int(f * 1000)), self.status.setText(m)))
        r.finished_ok.connect(done)
        r.failed.connect(fail)
        r.start()

    def _busy(self, on):
        self.prog.setVisible(on)
        self.cancel_btn.setVisible(on)
        self.prog.setValue(0)
        if on:
            self.reveal_btn.hide()
        self.update_summary()
        if on:
            self.status.setText("Starting…")

    def cancel(self):
        if self.task is not None:
            self.task.cancel.set()


# ------------------------------------------------------------------ decode tab
class DecodePage(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.video = None
        self.out_dir = None
        self.task = None
        self.last_output = None

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(18)

        left = QtWidgets.QVBoxLayout()
        left.setSpacing(14)
        outer.addLayout(left, 11)
        self.drop = DropZone("Drop a Data2Video video here",
                             "Videos (*.mp4 *.webm *.mkv *.mov *.avi *.m4v);;All files (*)")
        self.drop.chosen.connect(self.set_video)
        left.addWidget(self.drop)

        oc = card()
        ol = QtWidgets.QVBoxLayout(oc)
        ol.setContentsMargins(18, 16, 18, 16)
        ol.setSpacing(8)
        ol.addWidget(section("Save the recovered file to"))
        orow = QtWidgets.QHBoxLayout()
        self.out_label = muted("Same folder as the video", wrap=False)
        btn = QtWidgets.QPushButton("Choose folder…")
        btn.clicked.connect(self.choose_dir)
        orow.addWidget(self.out_label, 1)
        orow.addWidget(btn)
        ol.addLayout(orow)
        left.addWidget(oc)

        hc = card()
        hl = QtWidgets.QVBoxLayout(hc)
        hl.setContentsMargins(18, 16, 18, 16)
        hl.setSpacing(6)
        hl.addWidget(section("How it works"))
        hl.addWidget(muted(
            "Every frame carries its own number and the settings it was made with, so any copy works: "
            "the file you uploaded, or one you downloaded back. A different resolution is fine too; "
            "frames are scaled back before reading. Missing or repeated frames are handled by the "
            "repair data, and the result is checked against the original's SHA-256 fingerprint."
        ))
        left.addWidget(hc)
        left.addStretch(1)

        self.go = QtWidgets.QPushButton("Recover file")
        self.go.setObjectName("primary")
        self.go.setEnabled(False)
        self.go.clicked.connect(lambda: self.run())
        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(10)
        actions.addWidget(self.go, 1)
        self.check_btn = QtWidgets.QPushButton("Check only")
        self.check_btn.setEnabled(False)
        self.check_btn.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)
        self.check_btn.setToolTip("Reads the whole video and tells you whether the file can be recovered,\n"
                                  "without saving it.")
        self.check_btn.clicked.connect(lambda: self.run(check_only=True))
        actions.addWidget(self.check_btn)
        left.addLayout(actions)
        pr = QtWidgets.QHBoxLayout()
        self.prog = QtWidgets.QProgressBar()
        self.prog.setTextVisible(False)
        self.prog.setRange(0, 1000)
        self.cancel_btn = QtWidgets.QPushButton("Cancel")
        self.cancel_btn.setObjectName("link")
        self.cancel_btn.clicked.connect(lambda: self.task and self.task.cancel.set())
        pr.addWidget(self.prog, 1)
        pr.addWidget(self.cancel_btn)
        left.addLayout(pr)
        self.status = muted("Choose a video to begin.")
        left.addWidget(self.status)
        self.prog.hide()
        self.cancel_btn.hide()

        # results
        rc = card()
        rl = QtWidgets.QVBoxLayout(rc)
        rl.setContentsMargins(20, 18, 20, 20)
        rl.setSpacing(10)
        rh = QtWidgets.QHBoxLayout()
        rh.addWidget(section("Result"))
        rh.addStretch(1)
        self.chip = Chip()
        self.chip.set("Waiting", MUTED)
        rh.addWidget(self.chip)
        rl.addLayout(rh)
        self.name = QtWidgets.QLabel("–")
        self.name.setObjectName("stat")
        self.name.setWordWrap(True)
        rl.addWidget(self.name)
        self.detail = muted()
        rl.addWidget(self.detail)
        rl.addSpacing(6)
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(12)
        self.st = {}
        for i, (k, lab) in enumerate((("frames", "frames read"), ("missing", "frames missing"),
                                      ("dupes", "repeated frames"), ("fixed", "bytes repaired"),
                                      ("lost", "blocks beyond repair"), ("time", "time taken"))):
            self.st[k] = Stat(lab)
            grid.addWidget(self.st[k], i // 2, i % 2)
        rl.addLayout(grid)
        rl.addSpacing(4)
        rl.addWidget(section("Repair budget used (worst block)"))
        self.budget = Bar(8)
        rl.addWidget(self.budget)
        self.budget_note = muted()
        rl.addWidget(self.budget_note)
        self.reveal_btn = QtWidgets.QPushButton("Show in folder")
        self.reveal_btn.clicked.connect(lambda: reveal(self.last_output))
        self.reveal_btn.hide()
        rl.addWidget(self.reveal_btn, 0, Qt.AlignLeft)
        rl.addStretch(1)
        outer.addWidget(rc, 9)

    def set_video(self, path):
        self.video = path
        try:
            info = ffmpeg_io.probe(path)
            detail = f"{info.width}×{info.height} · {duration(info.duration)} · {info.codec}"
        except Exception:
            detail = human(os.path.getsize(path))
        self.drop.set_path(path, detail)
        self.go.setEnabled(self.task is None)
        self.check_btn.setEnabled(self.task is None)
        self.status.setText("Ready.")

    def choose_dir(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Save recovered files to")
        if d:
            self.out_dir = d
            self.out_label.setText(d)

    def run(self, check_only=False):
        # No output folder means the decoder writes nothing.
        out_dir = None if check_only else self.out_dir or os.path.dirname(os.path.abspath(self.video))
        path = self.video
        r = Runner(lambda p, c: decode_video(path, out_dir, progress=p, cancel=c), self)
        self.task = r
        self.go.setEnabled(False)
        self.check_btn.setEnabled(False)
        self.prog.show()
        self.cancel_btn.show()
        self.prog.setValue(0)
        self.reveal_btn.hide()
        self.chip.set("Working", MUTED)

        def done(rep):
            self._idle()
            self.last_output = rep.output
            self.name.setText(rep.name if check_only else os.path.basename(rep.output))
            if check_only:
                self.chip.set("Recoverable" if rep.sha256_ok else "Damaged", GOOD if rep.sha256_ok else BAD)
                self.detail.setText(
                    f"{human(rep.size)}. The SHA-256 fingerprint matches the original. Nothing was saved."
                    if rep.sha256_ok else
                    "This copy can't give back an exact file: the fingerprint doesn't match. Nothing was saved."
                )
            elif rep.sha256_ok:
                self.chip.set("Exact copy", GOOD)
                self.detail.setText(f"{human(rep.size)}. The SHA-256 fingerprint matches the original.")
            else:
                self.chip.set("Damaged", BAD)
                self.detail.setText("Saved with .DAMAGED in the name: it doesn't match the original's fingerprint.")
            self.st["frames"].set(f"{rep.frames_read:,} of {rep.frames_expected:,}")
            self.st["missing"].set(f"{rep.frames_missing:,}")
            self.st["dupes"].set(f"{rep.duplicate_frames:,}")
            self.st["fixed"].set(f"{rep.bytes_repaired:,}")
            self.st["lost"].set(f"{rep.codewords_failed:,}")
            self.st["time"].set(f"{rep.elapsed:,.1f} s")
            used = min(rep.worst_budget, 1.0)
            self.budget.set([(used, GOOD if used <= 0.5 else WARN if used < 1 else BAD)])
            self.budget_note.setText(
                "No repairs were needed." if rep.bytes_repaired == 0 else
                f"{used * 100:.0f}% of the most damaged block's repair data was needed."
                if rep.codewords_failed == 0 else "Some blocks had more damage than the repair data could fix."
            )
            self.reveal_btn.setVisible(not check_only)
            self.status.setText("Done.")

        def fail(msg):
            self._idle()
            self.chip.set("Failed" if msg != "Cancelled" else "Cancelled", BAD if msg != "Cancelled" else MUTED)
            self.status.setText(msg)

        r.progressed.connect(lambda f, m: (self.prog.setValue(int(f * 1000)), self.status.setText(m)))
        r.finished_ok.connect(done)
        r.failed.connect(fail)
        r.start()

    def _idle(self):
        self.task = None
        self.prog.hide()
        self.cancel_btn.hide()
        self.go.setEnabled(bool(self.video))
        self.check_btn.setEnabled(bool(self.video))


# ---------------------------------------------------------------------- window
def icon_image(size: int = 64) -> QtGui.QImage:
    """The app icon: a 4 x 4 grid of data blocks. Drawn on a 64-unit grid."""
    img = QtGui.QImage(size, size, QtGui.QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    p.setBrush(QtGui.QColor(CARD))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QtCore.QRectF(2, 2, 60, 60), 14, 14)
    pattern = [0b1011, 0b0110, 0b1101, 0b0011]
    for r, bits in enumerate(pattern):
        for c in range(4):
            on = bits >> (3 - c) & 1
            p.setBrush(QtGui.QColor(ACCENT if on else OVER))
            p.drawRoundedRect(QtCore.QRectF(12 + c * 10.5, 12 + r * 10.5, 8.5, 8.5), 2, 2)
    p.end()
    return img


def app_icon() -> QtGui.QIcon:
    icon = QtGui.QIcon()
    for size in (16, 32, 48, 64, 128, 256):
        icon.addPixmap(QtGui.QPixmap.fromImage(icon_image(size)))
    return icon


class Window(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Data2Video")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(900, 600)
        screen = QtGui.QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QtCore.QRect(0, 0, 1280, 900)
        self.resize(min(1200, avail.width() - 40), min(860, avail.height() - 60))
        root = QtWidgets.QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        v = QtWidgets.QVBoxLayout(root)
        v.setContentsMargins(28, 22, 28, 22)
        v.setSpacing(18)

        head = QtWidgets.QHBoxLayout()
        icon = QtWidgets.QLabel()
        icon.setPixmap(app_icon().pixmap(40, 40))
        head.addWidget(icon)
        head.addSpacing(6)
        tv = QtWidgets.QVBoxLayout()
        tv.setSpacing(0)
        t = QtWidgets.QLabel("Data2Video")
        t.setObjectName("title")
        tag = QtWidgets.QLabel("Any file in, a video out, and back again.")
        tag.setObjectName("tagline")
        tv.addWidget(t)
        tv.addWidget(tag)
        head.addLayout(tv)
        head.addStretch(1)

        seg = QtWidgets.QFrame()
        seg.setObjectName("segBox")
        sl = QtWidgets.QHBoxLayout(seg)
        sl.setContentsMargins(4, 4, 4, 4)
        sl.setSpacing(4)
        self.b_enc = QtWidgets.QPushButton("File → Video")
        self.b_dec = QtWidgets.QPushButton("Video → File")
        group = QtWidgets.QButtonGroup(self)
        for i, b in enumerate((self.b_enc, self.b_dec)):
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            group.addButton(b, i)
            sl.addWidget(b)
        self.b_enc.setChecked(True)
        head.addWidget(seg)
        v.addLayout(head)

        self.stack = QtWidgets.QStackedWidget()
        self.enc = EncodePage()
        self.dec = DecodePage()
        self.stack.addWidget(self.enc)
        self.stack.addWidget(self.dec)
        group.idClicked.connect(self.stack.setCurrentIndex)
        v.addWidget(self.stack, 1)

        foot = muted(f"v{__version__}  ·  ffmpeg: {os.path.basename(ffmpeg_io.ffmpeg_exe())}", wrap=False)
        foot.setStyleSheet(f"color: {OVER}; font-size: 8.5pt;")
        v.addWidget(foot)


def main():
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("data2video.app")
        except Exception:
            pass
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    pal = app.palette()
    pal.setColor(QtGui.QPalette.Window, QtGui.QColor(BG))
    pal.setColor(QtGui.QPalette.Base, QtGui.QColor(FIELD))
    pal.setColor(QtGui.QPalette.Text, QtGui.QColor(TEXT))
    pal.setColor(QtGui.QPalette.WindowText, QtGui.QColor(TEXT))
    pal.setColor(QtGui.QPalette.ButtonText, QtGui.QColor(TEXT))
    pal.setColor(QtGui.QPalette.Button, QtGui.QColor(FIELD))
    pal.setColor(QtGui.QPalette.Highlight, QtGui.QColor("#2a3242"))
    app.setPalette(pal)
    w = Window()
    w.show()
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        w.enc.set_file(sys.argv[1])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
