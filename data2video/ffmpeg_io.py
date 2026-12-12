"""Talking to ffmpeg: which formats exist, writing raw frames in, reading them out."""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

import numpy as np

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


@functools.lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    env = os.environ.get("DATA2VIDEO_FFMPEG")
    if env:
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # pragma: no cover
        raise RuntimeError("ffmpeg not found. Install it or `pip install imageio-ffmpeg`.") from e


# Every child stream is set explicitly: a windowed (no console) build has no
# standard handles to pass on, and Windows refuses to start the child otherwise.
def _run(args, **kw):
    return subprocess.run([ffmpeg_exe(), *args], stdin=subprocess.DEVNULL, capture_output=True,
                          creationflags=_NO_WINDOW, **kw)


@functools.lru_cache(maxsize=1)
def encoders() -> frozenset:
    out = _run(["-hide_banner", "-encoders"]).stdout.decode("utf-8", "replace")
    names = set()
    for line in out.splitlines():
        m = re.match(r"\s*V\S{5}\s+(\S+)", line)
        if m:
            names.add(m.group(1))
    return frozenset(names)


@dataclass(frozen=True)
class Format:
    key: str
    label: str
    ext: str
    encoder: str
    note: str
    lossless: bool = False
    crf: tuple = ()  # (maximum, high, standard)


FORMATS = [
    Format("mp4-h264", "MP4 · H.264", "mp4", "libx264",
           "What YouTube recommends uploading. Plays everywhere.", crf=(10, 16, 22)),
    Format("mp4-hevc", "MP4 · H.265 / HEVC", "mp4", "libx265",
           "Smaller than H.264 at the same quality.", crf=(12, 18, 24)),
    Format("webm-vp9", "WebM · VP9", "webm", "libvpx-vp9",
           "Open format, YouTube's own playback codec.", crf=(12, 22, 31)),
    Format("mp4-av1", "MP4 · AV1", "mp4", "libaom-av1",
           "Smallest files, but very slow to encode.", crf=(16, 24, 32)),
    Format("mkv-ffv1", "MKV · FFV1 (lossless)", "mkv", "ffv1",
           "Bit-exact. Huge, but every setting survives. For local archives.", lossless=True),
    Format("mov-prores", "MOV · ProRes 422 HQ", "mov", "prores_ks",
           "Editing-grade, near-lossless. Very large files."),
]
FORMAT_BY_KEY = {f.key: f for f in FORMATS}

COLOR_TAGS = ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]

QUALITY = {"max": 0, "high": 1, "standard": 2}
QUALITY_LABELS = {"max": "Maximum", "high": "High", "standard": "Standard"}


def available_formats():
    have = encoders()
    return [f for f in FORMATS if f.encoder in have]


def codec_args(fmt_key: str, quality: str, fps: int) -> list[str]:
    f = FORMAT_BY_KEY[fmt_key]
    q = f.crf[QUALITY.get(quality, 1)] if f.crf else None
    gop = str(max(1, fps // 2))  # YouTube asks for a keyframe every half second
    tags = COLOR_TAGS
    if f.encoder == "libx264":
        a = ["-c:v", "libx264", "-preset", "medium", "-crf", str(q), "-profile:v", "high",
             "-pix_fmt", "yuv420p", "-g", gop, "-bf", "2", "-movflags", "+faststart"]
    elif f.encoder == "libx265":
        a = ["-c:v", "libx265", "-preset", "medium", "-crf", str(q), "-pix_fmt", "yuv420p",
             "-tag:v", "hvc1", "-x265-params", "log-level=error", "-movflags", "+faststart"]
    elif f.encoder == "libvpx-vp9":
        a = ["-c:v", "libvpx-vp9", "-crf", str(q), "-b:v", "0", "-deadline", "good",
             "-cpu-used", "4", "-row-mt", "1", "-pix_fmt", "yuv420p"]
    elif f.encoder == "libaom-av1":
        a = ["-c:v", "libaom-av1", "-crf", str(q), "-b:v", "0", "-cpu-used", "6", "-row-mt", "1",
             "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    elif f.encoder == "ffv1":
        a = ["-c:v", "ffv1", "-level", "3", "-g", "1", "-slicecrc", "1", "-pix_fmt", "yuv420p"]
    elif f.encoder == "prores_ks":
        a = ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"]
    else:  # pragma: no cover
        raise ValueError(fmt_key)
    return a + tags


# Bitrates YouTube serves (kbps, 24-30 fps). Published figures put 1080p VP9/AV1
# at roughly 2.5-5 Mbps, 4K at 15-25 Mbps and 8K AV1 at 20-50 Mbps; data videos
# are as complex as content gets, so they hit these ceilings. "worst" is the low
# end of each range.
YOUTUBE_KBPS = {
    "worst":   [(480, 700), (720, 1300), (1080, 2500), (1440, 7000), (2160, 15000), (4320, 20000)],
    "typical": [(480, 1100), (720, 2000), (1080, 4000), (1440, 10000), (2160, 20000), (4320, 35000)],
}


def youtube_kbps(height: int, fps: int, case: str = "worst") -> int:
    table = YOUTUBE_KBPS[case]
    rate = table[-1][1]
    for h, r in table:
        if height <= h:
            rate = r
            break
    return int(rate * (1.5 if fps > 30 else 1.0))


def youtube_sim_args(kbps: int) -> list[str]:
    """A stand-in for YouTube's re-encode: quality-targeted H.264 squeezed under a
    hard bitrate ceiling. YouTube's own VP9/AV1 encoders are more efficient than
    this, so passing here is on the safe side."""
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "23", "-maxrate", f"{kbps}k",
            "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p"]


class Writer:
    """Pipes raw yuv420p frames into an ffmpeg encode."""

    def __init__(self, path: str, width: int, height: int, fps: int, args: list[str]):
        self.path = path
        self._err = tempfile.TemporaryFile()
        # The raw frames are tagged with the same color standard the output is
        # tagged with. Without this, newer ffmpeg "corrects" the colors between
        # standards and mixes the color bits into the brightness bits.
        cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{width}x{height}", "-r", str(fps),
               *COLOR_TAGS, "-i", "-", *args, path]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._err,
                                  creationflags=_NO_WINDOW)

    def write(self, Y, U, V):
        try:
            self.p.stdin.write(Y.tobytes())
            self.p.stdin.write(U.tobytes())
            self.p.stdin.write(V.tobytes())
        except (BrokenPipeError, OSError):
            self.p.wait()
            raise RuntimeError("ffmpeg stopped: " + self._stderr())

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        code = self.p.wait()
        if code != 0:
            raise RuntimeError("ffmpeg failed: " + self._stderr())

    def abort(self):
        try:
            self.p.kill()
        except OSError:
            pass
        self.p.wait()

    def _stderr(self):
        self._err.seek(0)
        return self._err.read().decode("utf-8", "replace").strip()[-2000:]


class Reader:
    """Decodes a video to raw yuv420p frames, optionally rescaled."""

    def __init__(self, path: str, width: int, height: int, scale: bool = False):
        self.w, self.h = width, height
        self.frame_bytes = width * height * 3 // 2
        self._err = tempfile.TemporaryFile()
        vf = ["-vf", f"scale={width}:{height}:flags=bicubic"] if scale else []
        cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:v:0",
               "-fps_mode", "passthrough", *vf, "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"]
        self.p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=self._err,
                                  creationflags=_NO_WINDOW, bufsize=self.frame_bytes)

    def __iter__(self):
        w, h = self.w, self.h
        n = self.frame_bytes
        while True:
            buf = self.p.stdout.read(n)
            if not buf or len(buf) < n:
                break
            a = np.frombuffer(buf, dtype=np.uint8)
            Y = a[: w * h].reshape(h, w)
            U = a[w * h : w * h + (w // 2) * (h // 2)].reshape(h // 2, w // 2)
            V = a[w * h + (w // 2) * (h // 2) :].reshape(h // 2, w // 2)
            yield Y, U, V

    def close(self):
        try:
            self.p.stdout.close()
        except OSError:
            pass
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()

    def error_text(self):
        self._err.seek(0)
        return self._err.read().decode("utf-8", "replace").strip()[-2000:]


@dataclass
class VideoInfo:
    width: int
    height: int
    fps: float
    duration: float
    codec: str


def probe(path: str) -> VideoInfo:
    err = _run(["-hide_banner", "-i", path]).stderr.decode("utf-8", "replace")
    m = re.search(r"Stream #\S+.*?Video: (\w+).*?, (\d{2,5})x(\d{2,5})", err)
    if not m:
        raise ValueError("no video stream found in this file")
    fps = re.search(r"([\d.]+) fps", err)
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    seconds = 0.0
    if dur:
        seconds = int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))
    return VideoInfo(int(m.group(2)), int(m.group(3)), float(fps.group(1)) if fps else 30.0, seconds, m.group(1))


def transcode(src: str, dst: str, args: list[str]):
    r = _run(["-y", "-hide_banner", "-loglevel", "error", "-i", src, *args, dst])
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + r.stderr.decode("utf-8", "replace")[-2000:])
