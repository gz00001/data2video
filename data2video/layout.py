"""Frame geometry: where every bit goes inside a video frame.

Frames are built directly in YUV 4:2:0, the format YouTube and nearly every
video codec store internally, so nothing gets lost to an RGB round trip.

    +--------------------------------------------------+
    | header strip: 2 x 160 big cells, 1 bit each      |  frame number + settings,
    |                                                  |  protected by RS(40, 20)
    +--------------------------------------------------+
    | calibration row: every level, repeated           |  sets read thresholds
    | data cells (block x block px)                    |
    | ...                                              |
    +--------------------------------------------------+

Header cells are sized as a fraction of the frame width, so the header can be
read at any resolution before the decoder knows anything else.

Each data cell carries `luma_bits` in its brightness (2, 4 or 8 gray levels,
Gray-coded so a one-level slip costs one bit) and, when color is on, one bit in
each color-difference channel (Cb, Cr).

Raw mode (luma_bits = 8) is for lossless formats only: every pixel below the
header is simply a byte of data, in all three planes when color is on.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, asdict, replace

import numpy as np
import reedsolo

HDR_COLS = 160
HDR_ROWS = 2
HDR_DATA = 20
HDR_PARITY = 20
MAGIC = b"DV"
VERSION = 1

Y_LO, Y_HI = 16, 235  # video ("limited") range, untouched by any player or encoder
UV_MID = 128
CHROMA_DELTA = 64     # color bits sit at 128 +/- this

MAX_DIM = 16382  # 14 bits per side: 12 in bytes 5-7 of the header, 2 more in byte 19

_hdr_rs = reedsolo.RSCodec(HDR_PARITY)


@dataclass
class Settings:
    width: int = 3840
    height: int = 2160
    fps: int = 30
    block: int = 8          # data cell size in pixels
    luma_bits: int = 1      # 1, 2 or 3 bits of brightness per cell; 8 = raw bytes (lossless only)
    color: bool = False     # +1 bit in Cb and +1 bit in Cr per cell
    nsym: int = 32          # Reed-Solomon repair bytes per 255-byte codeword
    spread: int = 30        # frames each codeword is spread across
    fmt: str = "mp4-h264"
    quality: str = "high"
    compression: str = "zlib"

    def to_dict(self):
        return asdict(self)

    def with_(self, **kw):
        return replace(self, **kw)


@dataclass
class FrameHeader:
    width: int
    height: int
    fps: int
    block: int
    luma_bits: int
    color: bool
    nsym: int
    frame: int
    total_cw: int
    cw_per_seg: int

    def same_stream(self, other: "FrameHeader") -> bool:
        a = asdict(self)
        b = asdict(other)
        a.pop("frame")
        b.pop("frame")
        return a == b


def gray(n):
    return n ^ (n >> 1)


def keystream(frame: int, n: int) -> np.ndarray:
    """Whitening bytes for one frame. Makes every frame look like noise, whatever
    the file holds, so the codec sees the same kind of picture every time."""
    seed = b"data2video/" + frame.to_bytes(4, "big")
    return np.frombuffer(hashlib.shake_128(seed).digest(n), dtype=np.uint8)


class Layout:
    def __init__(self, s: Settings):
        W, H, B = s.width, s.height, s.block
        if W % 2 or H % 2:
            raise ValueError("width and height must be even")
        if not 1 <= W <= MAX_DIM or not 1 <= H <= MAX_DIM:
            raise ValueError(f"resolution must be at most {MAX_DIM} x {MAX_DIM}")
        if not 1 <= B <= 64:
            raise ValueError("block size must be 1 to 64 pixels")
        if s.luma_bits not in (1, 2, 3, 8):
            raise ValueError("luma bits must be 1, 2, 3 or 8")
        self.raw = s.luma_bits == 8
        if self.raw and B != 1:
            raise ValueError("raw mode stores one byte per pixel, so blocks must be 1 px")
        if s.color and B % 2 and not self.raw:
            raise ValueError("color needs an even block size")
        self.s = s
        self.W, self.H, self.B = W, H, B
        self.lb = s.luma_bits
        self.nl = 1 << s.luma_bits
        self.color = bool(s.color)
        self.bpc = self.lb + (2 if self.color else 0)

        # Header strip geometry.
        self.hx = np.round(np.arange(HDR_COLS + 1) * W / HDR_COLS).astype(int)
        self.hy = np.round(np.arange(HDR_ROWS + 1) * W / HDR_COLS).astype(int)
        self.hdr_h = int(self.hy[-1])
        # Data starts on a 16-pixel line so cells line up with codec blocks.
        self.y0 = -(-self.hdr_h // 16) * 16
        self.cols = W // B
        self.rows = (H - self.y0) // B
        if self.rows < 2 or self.cols < 1:
            raise ValueError("frame too small for this block size")
        self.data_cells = (self.rows - 1) * self.cols
        self.capacity = self.data_cells * self.bpc // 8  # payload bytes per frame
        if self.raw:
            self.rows, self.cols = H - self.y0, W
            self.data_cells = self.rows * self.cols
            self._ny = self.data_cells
            self._nc = (self.rows // 2) * (W // 2) if self.color else 0
            self.capacity = self._ny + 2 * self._nc
        if self.capacity < 1:
            raise ValueError("frame holds no data at these settings")

        self.levels = np.round(np.linspace(Y_LO, Y_HI, min(self.nl, 8))).astype(np.uint8)
        # level index -> Gray code symbol, and back
        self.sym_of_level = gray(np.arange(self.nl))
        self.level_of_sym = np.argsort(self.sym_of_level)

        # Calibration row: cycles through every luma level and color combination.
        j = np.arange(self.cols)
        self.cal_l = j % self.nl
        self.cal_cb = (j // self.nl) % 2
        self.cal_cr = (j // (2 * self.nl)) % 2

        # Header cell index for every pixel of the header strip.
        ys = np.arange(self.hdr_h)
        xs = np.arange(W)
        ry = np.searchsorted(self.hy, ys, side="right") - 1
        cx = np.searchsorted(self.hx, xs, side="right") - 1
        self._hdr_map = ry[:, None] * HDR_COLS + cx[None, :]

        m = B // 4 if B >= 4 else 0
        self._in = (m, B - m)  # inner part of a cell that gets averaged
        bc = B // 2
        mc = bc // 4 if bc >= 4 else 0
        self._in_c = (mc, bc - mc)

    # ------------------------------------------------------------------ sizes
    def overhead(self):
        """Fractions of the frame's pixels: (data cells, header + calibration + unused)."""
        total = self.W * self.H
        data = self.data_cells * self.B * self.B
        return data / total, 1 - data / total

    # ---------------------------------------------------------------- headers
    def pack_header(self, frame: int, total_cw: int, cw_per_seg: int) -> np.ndarray:
        s = self.s
        b = bytearray(HDR_DATA)
        b[0:2] = MAGIC
        b[2] = VERSION
        b[3] = (0 if s.luma_bits == 8 else s.luma_bits) | (4 if s.color else 0)
        b[4] = s.block
        b[5:8] = (((s.width & 0xFFF) << 12) | (s.height & 0xFFF)).to_bytes(3, "big")
        b[8:11] = frame.to_bytes(3, "big")
        b[11:15] = total_cw.to_bytes(4, "big")
        b[15] = s.nsym
        b[16:18] = cw_per_seg.to_bytes(2, "big")
        b[18] = s.fps & 0xFF
        b[19] = (s.width >> 12) | ((s.height >> 12) << 2)  # high bits, so 8K fits
        coded = bytes(_hdr_rs.encode(bytes(b)))
        return np.unpackbits(np.frombuffer(coded, dtype=np.uint8))

    # -------------------------------------------------------------- rendering
    def render(self, payload: np.ndarray, frame: int, hdr_bits: np.ndarray):
        """payload: up to `capacity` bytes. Returns (Y, U, V) uint8 planes."""
        W, H, B = self.W, self.H, self.B
        Y = np.full((H, W), 128, dtype=np.uint8)
        U = np.full((H // 2, W // 2), UV_MID, dtype=np.uint8)
        V = np.full((H // 2, W // 2), UV_MID, dtype=np.uint8)

        Y[: self.hdr_h] = np.where(hdr_bits[self._hdr_map], Y_HI, Y_LO).astype(np.uint8)

        buf = np.zeros(self.capacity, dtype=np.uint8)
        buf[: len(payload)] = payload
        buf ^= keystream(frame, self.capacity)
        if self.raw:
            Y[self.y0 :] = buf[: self._ny].reshape(self.rows, W)
            if self.color:
                y0c, h2 = self.y0 // 2, self.rows // 2
                U[y0c : y0c + h2] = buf[self._ny : self._ny + self._nc].reshape(h2, W // 2)
                V[y0c : y0c + h2] = buf[self._ny + self._nc :].reshape(h2, W // 2)
            return Y, U, V
        bits = np.unpackbits(buf)
        need = self.data_cells * self.bpc
        if bits.size < need:
            bits = np.concatenate([bits, np.zeros(need - bits.size, dtype=np.uint8)])
        bits = bits[:need].reshape(self.data_cells, self.bpc)

        weights = (1 << np.arange(self.lb - 1, -1, -1)).astype(np.uint8)
        sym = bits[:, : self.lb] @ weights
        lvl = self.level_of_sym[sym]

        grid = np.empty((self.rows, self.cols), dtype=np.uint8)
        grid[0] = self.levels[self.cal_l]
        grid[1:] = self.levels[lvl].reshape(self.rows - 1, self.cols)
        Y[self.y0 : self.y0 + self.rows * B, : self.cols * B] = _blow_up(grid, B)

        if self.color:
            bc = B // 2
            y0c = self.y0 // 2
            for plane, cal, col in ((U, self.cal_cb, self.lb), (V, self.cal_cr, self.lb + 1)):
                g = np.empty((self.rows, self.cols), dtype=np.uint8)
                g[0] = np.where(cal, UV_MID + CHROMA_DELTA, UV_MID - CHROMA_DELTA)
                g[1:] = np.where(bits[:, col], UV_MID + CHROMA_DELTA, UV_MID - CHROMA_DELTA).reshape(
                    self.rows - 1, self.cols
                )
                plane[y0c : y0c + self.rows * bc, : self.cols * bc] = _blow_up(g, bc)
        return Y, U, V

    # ---------------------------------------------------------------- reading
    def read_payload(self, Y, U, V, frame: int) -> np.ndarray:
        if self.raw:
            parts = [Y[self.y0 :].ravel()]
            if self.color:
                y0c, h2 = self.y0 // 2, self.rows // 2
                parts += [U[y0c : y0c + h2].ravel(), V[y0c : y0c + h2].ravel()]
            return np.concatenate(parts) ^ keystream(frame, self.capacity)
        B = self.B
        a, b = self._in
        region = Y[self.y0 : self.y0 + self.rows * B, : self.cols * B]
        cells = _cell_means(region, self.rows, self.cols, B, a, b)

        cal = cells[0]
        thr = _thresholds(cal, self.cal_l, self.levels.astype(np.float32))
        lvl = np.searchsorted(thr, cells[1:].ravel())
        sym = self.sym_of_level[lvl]
        parts = [((sym[:, None] >> np.arange(self.lb - 1, -1, -1)) & 1).astype(np.uint8)]

        if self.color:
            bc = B // 2
            ac, bcc = self._in_c
            y0c = self.y0 // 2
            nominal = np.array([UV_MID - CHROMA_DELTA, UV_MID + CHROMA_DELTA], dtype=np.float32)
            for plane, calbits in ((U, self.cal_cb), (V, self.cal_cr)):
                reg = plane[y0c : y0c + self.rows * bc, : self.cols * bc]
                cm = _cell_means(reg, self.rows, self.cols, bc, ac, bcc)
                t = _thresholds(cm[0], calbits, nominal)
                parts.append((cm[1:].ravel() > t[0]).astype(np.uint8)[:, None])

        bits = np.concatenate(parts, axis=1).ravel()[: self.capacity * 8]
        out = np.packbits(bits)
        out ^= keystream(frame, self.capacity)
        return out


def read_header(Y: np.ndarray):
    """Read the header strip of a frame at whatever resolution it has.

    Returns a FrameHeader, or None if the strip can't be read."""
    h, w = Y.shape
    cell = w / HDR_COLS
    if HDR_ROWS * cell > h:
        return None
    vals = np.empty(HDR_ROWS * HDR_COLS, dtype=np.float32)
    k = 0
    for r in range(HDR_ROWS):
        y1, y2 = (r + 0.25) * cell, (r + 0.75) * cell
        ya, yb = int(y1), max(int(y1) + 1, int(np.ceil(y2)))
        rows = Y[ya:yb].astype(np.float32)
        for c in range(HDR_COLS):
            x1, x2 = (c + 0.25) * cell, (c + 0.75) * cell
            xa, xb = int(x1), max(int(x1) + 1, int(np.ceil(x2)))
            vals[k] = rows[:, xa:xb].mean()
            k += 1
    lo, hi = np.percentile(vals, 10), np.percentile(vals, 90)
    if hi - lo < 40:
        return None
    bits = (vals > (lo + hi) / 2).astype(np.uint8)
    coded = np.packbits(bits).tobytes()
    try:
        data = bytes(_hdr_rs.decode(coded)[0])
    except reedsolo.ReedSolomonError:
        return None
    if data[0:2] != MAGIC or data[2] != VERSION:
        return None
    wh = int.from_bytes(data[5:8], "big")
    lb = data[3] & 3 or 8
    if data[4] == 0:
        return None
    return FrameHeader(
        width=(wh >> 12) | ((data[19] & 3) << 12),
        height=(wh & 0xFFF) | (((data[19] >> 2) & 3) << 12),
        fps=data[18],
        block=data[4],
        luma_bits=lb,
        color=bool(data[3] & 4),
        nsym=data[15],
        frame=int.from_bytes(data[8:11], "big"),
        total_cw=int.from_bytes(data[11:15], "big"),
        cw_per_seg=int.from_bytes(data[16:18], "big"),
    )


def settings_from_header(h: FrameHeader, base: Settings | None = None) -> Settings:
    base = base or Settings()
    return base.with_(
        width=h.width, height=h.height, fps=h.fps, block=h.block,
        luma_bits=h.luma_bits, color=h.color, nsym=h.nsym,
    )


# ---------------------------------------------------------------------- helpers
def _blow_up(grid: np.ndarray, b: int) -> np.ndarray:
    r, c = grid.shape
    if b == 1:
        return grid
    return np.broadcast_to(grid[:, None, :, None], (r, b, c, b)).reshape(r * b, c * b)


def _cell_means(region, rows, cols, b, a, z):
    """Average the inner [a, z) square of every b x b cell."""
    v = region.reshape(rows, b, cols, b)[:, a:z, :, a:z]
    return v.mean(axis=(1, 3), dtype=np.float32)


def _thresholds(cal_vals, cal_idx, nominal):
    """Midpoints between the measured brightness of each level in the calibration
    row. Falls back to the nominal levels if the measurement looks wrong."""
    n = len(nominal)
    means = np.array(
        [np.median(cal_vals[cal_idx == i]) if np.any(cal_idx == i) else nominal[i] for i in range(n)],
        dtype=np.float32,
    )
    if np.any(np.diff(means) < 4):
        means = nominal
    return (means[:-1] + means[1:]) / 2
