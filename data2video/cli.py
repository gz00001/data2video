"""Command line: data2video encode | decode | verify | test | info"""

from __future__ import annotations

import argparse
import os
import sys
import time

from . import ffmpeg_io, presets
from .codec import decode_video, encode_file, make_plan
from .layout import Layout, Settings
from .package import header_size
from .simulate import measure_bitrate, survival_test


def _settings(a) -> Settings:
    s = presets.PRESETS[a.preset][2]
    over = {}
    if a.resolution:
        w, h = a.resolution.lower().split("x")
        over.update(width=int(w), height=int(h))
    for name in ("fps", "block", "luma_bits", "nsym", "spread", "fmt", "quality", "compression"):
        v = getattr(a, name, None)
        if v is not None:
            over[name] = v
    if a.color is not None:
        over["color"] = a.color
    return s.with_(**over)


def _bar(frac, width=30):
    frac = max(0.0, min(1.0, frac))
    n = round(frac * width)
    return "[" + "#" * n + "." * (width - n) + "]"


def _progress(frac, msg):
    sys.stderr.write(f"\r{_bar(frac)} {frac * 100:5.1f}%  {msg[:60]:<60}")
    sys.stderr.flush()


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1000 or unit == "GB":
            return f"{n:,.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1000


def cmd_encode(a):
    s = _settings(a)
    Layout(s)
    out = a.output or os.path.splitext(a.file)[0] + "." + ffmpeg_io.FORMAT_BY_KEY[s.fmt].ext
    r = encode_file(a.file, out, s, progress=_progress)
    sys.stderr.write("\n")
    print(f"Wrote {r.output}")
    print(f"  {r.frames:,} frames, {r.seconds:,.1f} s of video at {s.width}x{s.height} {s.fps} fps")
    print(f"  file {_human(r.input_bytes)} -> video {_human(r.video_bytes)}"
          f"  efficiency {_bar(r.input_bytes / r.video_bytes, 20)} {r.input_bytes / r.video_bytes * 100:.1f}%")


def cmd_decode(a):
    r = decode_video(a.video, a.out_dir or os.path.dirname(os.path.abspath(a.video)), progress=_progress)
    sys.stderr.write("\n")
    print(("Recovered " if r.sha256_ok else "DAMAGED: ") + r.output)
    _print_report(r)
    return 0 if r.sha256_ok else 1


def _print_report(r):
    print(f"  {r.size:,} bytes, checksum {'matches' if r.sha256_ok else 'DOES NOT MATCH'}")
    print(f"  frames read {r.frames_read:,}/{r.frames_expected:,}, missing {r.frames_missing:,}, duplicates {r.duplicate_frames:,}")
    print(f"  bytes repaired {r.bytes_repaired:,}, blocks beyond repair {r.codewords_failed:,} of {r.codewords:,}")


def cmd_verify(a):
    r = decode_video(a.video, progress=_progress)  # no output folder: nothing is written
    sys.stderr.write("\n")
    print(f"OK: {r.name} can be recovered" if r.sha256_ok else f"DAMAGED: {r.name}")
    _print_report(r)
    return 0 if r.sha256_ok else 1


def cmd_test(a):
    s = _settings(a)
    rep = survival_test(s, seconds=a.seconds, case=a.case, progress=_progress)
    sys.stderr.write("\n")
    print(f"{rep.verdict.upper()}: worst block used {min(rep.budget_used, 9.99) * 100:.0f}% of its repair budget"
          f" (YouTube-style cap {rep.youtube_kbps / 1000:.1f} Mbps)")
    return 0 if rep.passed else 1


def cmd_info(a):
    s = _settings(a)
    lay = Layout(s)
    print(f"{s.width}x{s.height} {s.fps} fps, {s.block} px blocks, "
          f"{'raw bytes' if lay.raw else f'{1 << s.luma_bits} gray levels'}{', color' if s.color else ''}")
    print(f"  {lay.capacity:,} bytes per frame before repair data")
    rates = measure_bitrate(s)
    print(f"  file data {rates.payload_per_second / 1000:,.0f} KB/s in a {rates.video_bytes_per_second * 8 / 1e6:,.1f} Mbps video")
    print(f"  efficiency {_bar(rates.efficiency, 20)} {rates.efficiency * 100:.1f}%")
    if a.file:
        size = os.path.getsize(a.file)
        p = make_plan(s, size + header_size(os.path.basename(a.file)), lay)
        print(f"  {os.path.basename(a.file)}: {p.frames:,} frames, {time.strftime('%H:%M:%S', time.gmtime(p.seconds))}"
              f", about {_human(p.frames * rates.video_bytes_per_frame)}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="data2video", description="Turn any file into a video, and back.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def settings_args(p):
        p.add_argument("--preset", choices=list(presets.PRESETS), default=presets.DEFAULT)
        p.add_argument("--resolution", help="e.g. 3840x2160")
        p.add_argument("--fps", type=int)
        p.add_argument("--block", type=int, help="data cell size in pixels")
        p.add_argument("--luma-bits", type=int, choices=[1, 2, 3, 8], help="bits of brightness per cell (8 = raw)")
        p.add_argument("--color", action=argparse.BooleanOptionalAction, default=None)
        p.add_argument("--nsym", type=int, help="repair bytes per 255-byte block")
        p.add_argument("--spread", type=int, help="frames each block is spread over")
        p.add_argument("--fmt", choices=[f.key for f in ffmpeg_io.FORMATS])
        p.add_argument("--quality", choices=list(ffmpeg_io.QUALITY))
        p.add_argument("--compression", choices=["none", "zlib", "lzma"])

    e = sub.add_parser("encode", help="file -> video")
    e.add_argument("file")
    e.add_argument("-o", "--output")
    settings_args(e)
    e.set_defaults(fn=cmd_encode)

    d = sub.add_parser("decode", help="video -> file")
    d.add_argument("video")
    d.add_argument("-o", "--out-dir")
    d.set_defaults(fn=cmd_decode)

    v = sub.add_parser("verify", help="check that a video can be turned back into its file, without saving it")
    v.add_argument("video")
    v.set_defaults(fn=cmd_verify)

    t = sub.add_parser("test", help="YouTube survival test for a set of settings")
    settings_args(t)
    t.add_argument("--seconds", type=float, default=2.0)
    t.add_argument("--case", choices=["worst", "typical"], default="worst")
    t.set_defaults(fn=cmd_test)

    i = sub.add_parser("info", help="capacity and efficiency for a set of settings")
    settings_args(i)
    i.add_argument("--file", help="also plan for this file")
    i.set_defaults(fn=cmd_info)

    a = ap.parse_args(argv)
    try:
        return a.fn(a) or 0
    except (ValueError, RuntimeError, OSError) as ex:
        sys.stderr.write(f"\nError: {ex}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
