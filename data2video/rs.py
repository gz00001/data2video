"""Reed-Solomon over GF(256), vectorised with numpy.

Bulk work (encoding every codeword, spotting damaged ones) runs as numpy array
operations across thousands of codewords at once. Repairing the few damaged
codewords is handed to the `reedsolo` package, which uses the same field
(primitive polynomial 0x11d), generator (2) and first consecutive root (0), so
the two agree bit for bit.
"""

from __future__ import annotations

import numpy as np
import reedsolo

PRIM = 0x11D
N = 255


def _build_tables():
    exp = np.zeros(512, dtype=np.uint8)
    log = np.zeros(256, dtype=np.int32)
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= PRIM
    exp[255:510] = exp[0:255]
    mul = np.zeros((256, 256), dtype=np.uint8)
    la = log[1:]
    mul[1:, 1:] = exp[(la[:, None] + la[None, :]) % 255]
    return exp, log, mul


EXP, LOG, MUL = _build_tables()


def generator_poly(nsym: int) -> np.ndarray:
    """g(x) = prod_{i<nsym} (x - alpha^i), highest degree first."""
    g = np.array([1], dtype=np.uint8)
    for i in range(nsym):
        root = EXP[i]
        ng = np.zeros(len(g) + 1, dtype=np.uint8)
        ng[:-1] = g
        ng[1:] ^= MUL[g, root]
        g = ng
    return g


class RSCode:
    """RS(255, 255 - nsym). nsym = 0 means no repair data at all."""

    def __init__(self, nsym: int):
        if not 0 <= nsym <= 254:
            raise ValueError("repair bytes must be between 0 and 254")
        self.nsym = nsym
        self.k = N - nsym
        if nsym:
            g = generator_poly(nsym)
            mulg = MUL[:, g[1:]]  # row f = f * g[1:], the LFSR feedback term
            # The LFSR register is kept as a ring buffer instead of being shifted
            # every step, so the feedback row is pre-rotated for each head position.
            cols = np.arange(nsym)
            self._ring = np.stack([mulg[:, (cols - h) % nsym] for h in range(nsym)])
            self._codec = reedsolo.RSCodec(nsym, nsize=N)

    def parity(self, data: np.ndarray) -> np.ndarray:
        """data: (n, k) uint8 -> parity bytes (n, nsym)."""
        n = data.shape[0]
        nsym = self.nsym
        dt = np.ascontiguousarray(data.T)
        reg = np.zeros((n, nsym), dtype=np.uint8)
        head = 0
        ring = self._ring
        for i in range(self.k):
            fb = dt[i] ^ reg[:, head]
            reg[:, head] = 0
            head = (head + 1) % nsym
            reg ^= ring[head][fb]
        return reg[:, (np.arange(nsym) + head) % nsym]

    def encode(self, data: np.ndarray) -> np.ndarray:
        """data: (n, k) uint8 -> systematic codewords (n, 255)."""
        out = np.empty((data.shape[0], N), dtype=np.uint8)
        out[:, : self.k] = data
        if self.nsym:
            out[:, self.k :] = self.parity(data)
        return out

    def damaged(self, cw: np.ndarray) -> np.ndarray:
        """cw: (n, 255) -> bool (n,), True where the parity doesn't match the data."""
        n = cw.shape[0]
        if not self.nsym or n == 0:
            return np.zeros(n, dtype=bool)
        return (self.parity(cw[:, : self.k]) != cw[:, self.k :]).any(axis=1)

    def repair(self, codeword: np.ndarray, erasures=None):
        """Fix one codeword in place.

        Returns (errors_fixed, erasures_used) or None when it can't be fixed.
        """
        if not self.nsym:
            return None
        erase = list(erasures) if erasures is not None and len(erasures) else None
        if erase is not None and len(erase) > self.nsym:
            erase = None  # too many to use; fall back to plain error correction
        try:
            _, full, errata = self._codec.decode(bytearray(codeword.tobytes()), erase_pos=erase)
        except reedsolo.ReedSolomonError:
            return None
        codeword[:] = np.frombuffer(bytes(full), dtype=np.uint8)
        used = len(erase) if erase else 0
        return max(0, len(errata) - used), used
