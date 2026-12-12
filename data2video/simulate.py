"""Measuring settings before committing to a long encode.

* measure_bitrate: encode a few sample frames to see how big the video will be.
* survival_test: push a few seconds of random data through the chosen format,
  then through a YouTube-style re-encode, then decode it, and report how much
  of the repair budget the damage used up.

Every frame is whitened noise whatever the file holds, so a short random
sample behaves like the real thing.
"""

from __future__ import annotations

import os
import tempfile
import time
from dataclasses import dataclass

import numpy as np

from . import ffmpeg_io
from .codec import decode_video, encode_bytes, make_plan
from .layout import Layout, Settings
from .rs import N


@dataclass
class Rates:
    payload_per_frame: int      # file bytes per frame, after repair data
    payload_per_second: float
    video_bytes_per_frame: float
    video_bytes_per_second: float

    @property
    def efficiency(self) -> float:
        """File bytes per video byte."""
        return self.payload_per_frame / self.video_bytes_per_frame if self.video_bytes_per_frame else 0.0


def payload_per_frame(s: Settings) -> int:
    lay = Layout(s)
    return lay.capacity * (N - s.nsym) // N


def measure_bitrate(s: Settings, frames: int | None = None, cancel=None) -> Rates:
    lay = Layout(s)
    frames = frames or max(6, min(24, s.fps // 2))
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "sample." + ffmpeg_io.FORMAT_BY_KEY[s.fmt].ext)
        w = ffmpeg_io.Writer(out, s.width, s.height, s.fps, ffmpeg_io.codec_args(s.fmt, s.quality, s.fps))
        rng = np.random.default_rng(1)
        try:
            for i in range(frames):
                if cancel is not None and cancel.is_set():
                    w.abort()
                    raise InterruptedError()
                payload = rng.integers(0, 256, lay.capacity, dtype=np.uint8)
                w.write(*lay.render(payload, i, lay.pack_header(i, 1, 1)))
            w.close()
        except Exception:
            w.abort()
            raise
        size = os.path.getsize(out)
    ppf = payload_per_frame(s)
    vbf = size / frames
    return Rates(ppf, ppf * s.fps, vbf, vbf * s.fps)


@dataclass
class SurvivalReport:
    passed: bool
    budget_used: float          # worst codeword: share of repair capacity used (1.0+ = lost data)
    bytes_repaired: int
    codewords: int
    codewords_failed: int
    frames: int
    youtube_kbps: int
    upload_bytes: int
    elapsed: float

    @property
    def verdict(self) -> str:
        if not self.passed:
            return "fails"
        if self.budget_used <= 0.5:
            return "survives"
        return "risky"


def survival_test(s: Settings, seconds: float = 2.0, case: str = "worst", kbps: int | None = None,
                  progress=None, cancel=None) -> SurvivalReport:
    t0 = time.time()
    rate = kbps or ffmpeg_io.youtube_kbps(s.height, s.fps, case)
    ppf = payload_per_frame(s)
    n = max(1, int(ppf * s.fps * seconds) - 200)
    data = np.random.default_rng(7).integers(0, 256, n, dtype=np.uint8).tobytes()
    st = s.with_(compression="none")
    with tempfile.TemporaryDirectory() as td:
        up = os.path.join(td, "upload." + ffmpeg_io.FORMAT_BY_KEY[s.fmt].ext)
        yt = os.path.join(td, "youtube.mp4")

        def stage(a, b, msg):
            return (lambda f, _m: progress(a + (b - a) * f, msg)) if progress else None

        encode_bytes("sample.bin", data, up, st, progress=stage(0.0, 0.35, "Encoding a sample"), cancel=cancel)
        if progress:
            progress(0.35, f"Squeezing it like YouTube would ({rate / 1000:.1f} Mbps cap)")
        ffmpeg_io.transcode(up, yt, ffmpeg_io.youtube_sim_args(rate))
        if progress:
            progress(0.75, "Decoding")
        try:
            rep = decode_video(yt, keep_data=True, progress=stage(0.75, 1.0, "Decoding"), cancel=cancel)
            ok = rep.data == data
            budget = rep.worst_budget if ok else max(1.0, rep.worst_budget)
            frames = rep.frames_expected
            repaired, cws, failed = rep.bytes_repaired, rep.codewords, rep.codewords_failed
        except ValueError:
            ok, budget, frames = False, float("inf"), make_plan(st, n).frames
            repaired, cws, failed = 0, 0, 0
        upload_bytes = os.path.getsize(up)
    return SurvivalReport(ok, budget, repaired, cws, failed, frames, rate, upload_bytes, time.time() - t0)
