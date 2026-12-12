"""File -> video and video -> file.

Stream layout
-------------
The packaged file is cut into Reed-Solomon codewords of 255 bytes
(255 - nsym data + nsym repair). Codewords are grouped into segments that span
about `spread` frames, and inside a segment they are interleaved column-wise:
byte 0 of every codeword, then byte 1 of every codeword, and so on. A burst of
damage (a smeared patch, a dropped frame) is then shared out as one or two bad
bytes in many codewords instead of wrecking a few of them.
"""

from __future__ import annotations

import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import ffmpeg_io, package
from .layout import Layout, Settings, read_header, settings_from_header
from .rs import RSCode, N


class Cancelled(Exception):
    pass


@dataclass
class Plan:
    capacity: int          # payload bytes per frame
    cw_total: int
    cw_per_seg: int
    stream_bytes: int
    frames: int
    seconds: float
    package_bytes: int


def cw_per_segment(s: Settings, lay: Layout, cw_total: int) -> int:
    m = math.ceil(max(1, s.spread) * lay.capacity / N)
    return max(1, min(m, cw_total, 65535))


def make_plan(s: Settings, package_bytes: int, lay: Layout | None = None) -> Plan:
    lay = lay or Layout(s)
    k = N - s.nsym
    cw_total = max(1, math.ceil(package_bytes / k))
    stream = cw_total * N
    frames = math.ceil(stream / lay.capacity)
    return Plan(lay.capacity, cw_total, cw_per_segment(s, lay, cw_total), stream, frames,
                frames / s.fps, package_bytes)


@dataclass
class EncodeReport:
    output: str
    frames: int
    seconds: float
    input_bytes: int
    package_bytes: int
    video_bytes: int
    elapsed: float


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def encode_bytes(name: str, data: bytes, dst: str, s: Settings, progress=None, cancel=None,
                 ffmpeg_args: list[str] | None = None) -> EncodeReport:
    t0 = time.time()
    lay = Layout(s)
    rs = RSCode(s.nsym)
    if progress:
        progress(0.0, "Packing file")
    pkg = package.build(name, data, s.compression)
    plan = make_plan(s, len(pkg), lay)
    k, m = rs.k, plan.cw_per_seg

    args = ffmpeg_args if ffmpeg_args is not None else ffmpeg_io.codec_args(s.fmt, s.quality, s.fps)
    w = ffmpeg_io.Writer(dst, s.width, s.height, s.fps, args)
    cap = lay.capacity
    pending = np.zeros(0, dtype=np.uint8)
    frame = 0
    ok = False
    try:
        for seg0 in range(0, plan.cw_total, m):
            _check(cancel)
            seg_cw = min(m, plan.cw_total - seg0)
            chunk = np.zeros(seg_cw * k, dtype=np.uint8)
            raw = np.frombuffer(pkg, dtype=np.uint8, count=max(0, min(len(pkg) - seg0 * k, seg_cw * k)),
                                offset=seg0 * k)
            chunk[: raw.size] = raw
            cw = rs.encode(chunk.reshape(seg_cw, k))
            pending = np.concatenate([pending, cw.T.reshape(-1)])
            while pending.size >= cap:
                _check(cancel)
                hdr = lay.pack_header(frame, plan.cw_total, m)
                w.write(*lay.render(pending[:cap], frame, hdr))
                pending = pending[cap:]
                frame += 1
                if progress:
                    progress(frame / plan.frames, f"Writing frame {frame:,} of {plan.frames:,}")
        if pending.size:
            hdr = lay.pack_header(frame, plan.cw_total, m)
            w.write(*lay.render(pending, frame, hdr))
            frame += 1
        w.close()
        ok = True
    finally:
        if not ok:
            w.abort()
            try:
                os.remove(dst)
            except OSError:
                pass
    if progress:
        progress(1.0, "Done")
    return EncodeReport(dst, frame, frame / s.fps, len(data), len(pkg), os.path.getsize(dst), time.time() - t0)


def encode_file(src: str, dst: str, s: Settings, progress=None, cancel=None) -> EncodeReport:
    data = Path(src).read_bytes()
    return encode_bytes(Path(src).name, data, dst, s, progress, cancel)


@dataclass
class DecodeReport:
    name: str = ""
    output: str = ""
    data: bytes | None = field(default=None, repr=False)
    size: int = 0
    sha256_ok: bool = False
    frames_expected: int = 0
    frames_read: int = 0
    frames_missing: int = 0
    duplicate_frames: int = 0
    unreadable_headers: int = 0
    codewords: int = 0
    codewords_repaired: int = 0
    codewords_failed: int = 0
    bytes_repaired: int = 0
    worst_budget: float = 0.0   # share of a codeword's repair capacity used, worst case
    settings: Settings | None = None
    video: ffmpeg_io.VideoInfo | None = None
    elapsed: float = 0.0


def decode_video(path: str, out_dir: str | None = None, progress=None, cancel=None,
                 keep_data: bool = False) -> DecodeReport:
    t0 = time.time()
    rep = DecodeReport()
    info = ffmpeg_io.probe(path)
    rep.video = info
    if progress:
        progress(0.0, "Looking for a Data2Video header")

    # 1. Find the settings from the first readable header, at the video's own size.
    first = None
    r = ffmpeg_io.Reader(path, info.width, info.height)
    try:
        for i, (Y, U, V) in enumerate(r):
            first = read_header(Y)
            if first or i >= 120:
                break
    finally:
        r.close()
    if first is None:
        raise ValueError("no Data2Video frames found in this video")

    s = settings_from_header(first)
    rep.settings = s
    lay = Layout(s)
    rs = RSCode(s.nsym)
    cap = lay.capacity
    total_cw, m = first.total_cw, first.cw_per_seg
    stream_len = total_cw * N
    nframes = math.ceil(stream_len / cap)
    rep.frames_expected = nframes
    rep.codewords = total_cw

    # 2. Read every frame, rescaled to the size it was made at if needed.
    stream = np.zeros(nframes * cap, dtype=np.uint8)
    have = np.zeros(nframes, dtype=bool)
    scale = (info.width, info.height) != (s.width, s.height)
    r = ffmpeg_io.Reader(path, s.width, s.height, scale=scale)
    last = -1
    try:
        for Y, U, V in r:
            _check(cancel)
            h = read_header(Y)
            if h is not None and h.same_stream(first):
                idx = h.frame
            else:
                rep.unreadable_headers += 1
                idx = last + 1  # best guess: the frame after the last good one
            if idx >= nframes or have[idx]:
                rep.duplicate_frames += 1
                continue
            stream[idx * cap : (idx + 1) * cap] = lay.read_payload(Y, U, V, idx)
            have[idx] = True
            last = idx
            rep.frames_read += 1
            if progress:
                progress(0.85 * rep.frames_read / nframes, f"Reading frame {rep.frames_read:,} of {nframes:,}")
    finally:
        r.close()
    rep.frames_missing = int((~have).sum())

    # Bytes from missing frames are known-bad: tell the decoder where they are.
    erased = np.repeat(~have, cap)[:stream_len]
    stream = stream[:stream_len]

    # 3. Undo the interleave and repair, segment by segment.
    if progress:
        progress(0.86, "Repairing errors")
    out = bytearray()
    worst = 0.0
    for seg0 in range(0, total_cw, m):
        _check(cancel)
        seg_cw = min(m, total_cw - seg0)
        a, b = seg0 * N, (seg0 + seg_cw) * N
        cw = np.ascontiguousarray(stream[a:b].reshape(N, seg_cw).T)
        er = erased[a:b].reshape(N, seg_cw).T
        suspect = rs.damaged(cw) | er.any(axis=1)
        for i in np.nonzero(suspect)[0]:
            pos = np.nonzero(er[i])[0]
            res = rs.repair(cw[i], pos)
            if res is None:
                rep.codewords_failed += 1
                worst = max(worst, 1.0 + 1e-9)
                continue
            errs, eras = res
            rep.codewords_repaired += 1
            rep.bytes_repaired += errs + eras
            worst = max(worst, (2 * errs + eras) / s.nsym)
        out += cw[:, : rs.k].tobytes()
        if progress:
            progress(0.86 + 0.12 * (seg0 + seg_cw) / total_cw, "Repairing errors")
    rep.worst_budget = worst

    # 4. Unpack, check the fingerprint, save.
    try:
        up = package.parse(bytes(out))
    except Exception as e:
        if rep.codewords_failed:
            raise ValueError(
                f"Too damaged to recover: {rep.codewords_failed:,} of {total_cw:,} blocks were beyond repair. "
                "Next time use more repair data, bigger blocks, fewer gray levels or a lower frame rate."
            ) from e
        raise
    rep.name = up.name
    rep.size = len(up.data)
    rep.sha256_ok = up.sha256_ok
    if keep_data:
        rep.data = up.data
    if out_dir is not None:
        rep.output = _save(out_dir, up.name, up.data, up.sha256_ok)
    rep.elapsed = time.time() - t0
    if progress:
        progress(1.0, "Done")
    return rep


def _save(out_dir: str, name: str, data: bytes, ok: bool) -> str:
    safe = os.path.basename(name.replace("\\", "/")) or "recovered.bin"
    stem, ext = os.path.splitext(safe)
    if not ok:
        stem += ".DAMAGED"
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, stem + ext)
    n = 1
    while os.path.exists(path):
        path = os.path.join(out_dir, f"{stem} ({n}){ext}")
        n += 1
    with open(path, "wb") as f:
        f.write(data)
    return path
