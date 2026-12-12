"""Entry point for the standalone Data2Video.exe.

`Data2Video.exe --selftest result.json` runs a small encode and decode inside
the packaged app (bundled ffmpeg included) and writes what happened to a file,
since a windowed exe has no console to print to.
"""

import json
import os
import sys
import tempfile
import traceback

if not getattr(sys, "frozen", False):  # run from a source checkout
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def selftest(out_path: str) -> int:
    result = {"ok": False}
    try:
        from data2video import ffmpeg_io
        from data2video.codec import decode_video, encode_bytes
        from data2video.presets import PRESETS

        result["ffmpeg"] = ffmpeg_io.ffmpeg_exe()
        result["formats"] = [f.key for f in ffmpeg_io.available_formats()]
        data = os.urandom(200_000)
        runs = {}
        with tempfile.TemporaryDirectory() as td:
            for key in ("yt-720", "lossless"):
                s = PRESETS[key][2].with_(width=1280, height=720)
                ext = ffmpeg_io.FORMAT_BY_KEY[s.fmt].ext
                video = os.path.join(td, f"{key}.{ext}")
                enc = encode_bytes("selftest.bin", data, video, s)
                dec = decode_video(video, keep_data=True)
                runs[key] = {"frames": enc.frames, "video_bytes": enc.video_bytes,
                             "identical": dec.data == data and dec.sha256_ok}
        result["runs"] = runs
        result["ok"] = all(r["identical"] for r in runs.values())
    except Exception:
        result["error"] = traceback.format_exc()
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        sys.exit(selftest(sys.argv[2]))
    from data2video.gui import main

    main()
