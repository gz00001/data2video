import os
import time
import subprocess

import numpy as np
import pytest
import reedsolo

from data2video import cli, ffmpeg_io, package
from data2video.codec import decode_video, encode_bytes
from data2video.layout import Layout, Settings, read_header
from data2video.rs import RSCode

RNG = np.random.default_rng(1234)


def rand(n):
    return RNG.integers(0, 256, n, dtype=np.uint8).tobytes()


# ------------------------------------------------------------------ Reed-Solomon
@pytest.mark.parametrize("nsym", [2, 16, 32, 64])
def test_rs_matches_reedsolo(nsym):
    rs = RSCode(nsym)
    ref = reedsolo.RSCodec(nsym, nsize=255)
    data = RNG.integers(0, 256, (40, rs.k), dtype=np.uint8)
    cw = rs.encode(data)
    for i in range(len(data)):
        assert bytes(ref.encode(bytearray(data[i].tobytes()))) == cw[i].tobytes()
    assert not rs.damaged(cw).any()


def test_rs_repairs_errors_and_erasures():
    rs = RSCode(32)
    data = RNG.integers(0, 256, (20, rs.k), dtype=np.uint8)
    cw = rs.encode(data)
    bad = cw.copy()
    bad[0, RNG.choice(255, 16, replace=False)] ^= 0x5A          # 16 errors: the limit
    erase = RNG.choice(255, 32, replace=False)
    bad[1, erase] = 0                                            # 32 erasures: the limit
    assert list(np.nonzero(rs.damaged(bad))[0]) == [0, 1]
    assert rs.repair(bad[0]) == (16, 0)
    assert rs.repair(bad[1], erase) is not None
    assert (bad == cw).all()


# ------------------------------------------------------------------ frame layout
@pytest.mark.parametrize("kw", [
    dict(block=8, luma_bits=1), dict(block=8, luma_bits=2), dict(block=5, luma_bits=3),
    dict(block=4, luma_bits=2, color=True), dict(block=1, luma_bits=3), dict(block=1, luma_bits=8),
    dict(block=1, luma_bits=8, color=True),
])
def test_frame_roundtrip(kw):
    lay = Layout(Settings(width=1280, height=720, **kw))
    payload = RNG.integers(0, 256, lay.capacity, dtype=np.uint8)
    Y, U, V = lay.render(payload, 42, lay.pack_header(42, 999, 7))
    h = read_header(Y)
    assert h is not None and h.frame == 42 and h.total_cw == 999 and h.cw_per_seg == 7
    assert (lay.read_payload(Y, U, V, 42) == payload).all()


def test_header_reads_at_other_resolutions():
    lay = Layout(Settings(width=1920, height=1080))
    Y, _, _ = lay.render(np.zeros(10, np.uint8), 5, lay.pack_header(5, 10, 3))
    small = Y.reshape(540, 2, 960, 2).mean(axis=(1, 3)).astype(np.uint8)  # 960x540
    h = read_header(small)
    assert h is not None and (h.width, h.height, h.frame) == (1920, 1080, 5)


def test_package_roundtrip():
    for method in ("none", "zlib", "lzma"):
        data = b"hello " * 1000
        up = package.parse(package.build("notes.txt", data, method))
        assert up.name == "notes.txt" and up.data == data and up.sha256_ok


# ------------------------------------------------------------------ full pipeline
def _ffmpeg(*args):
    subprocess.run([ffmpeg_io.ffmpeg_exe(), "-y", "-loglevel", "error", *args], check=True)


@pytest.fixture
def tmp(tmp_path):
    return str(tmp_path)


def test_lossless_raw(tmp):
    s = Settings(1280, 720, 30, 1, 8, True, 8, 30, "mkv-ffv1", compression="none")
    data = rand(3_000_000)
    out = os.path.join(tmp, "v.mkv")
    encode_bytes("a.bin", data, out, s)
    rep = decode_video(out, keep_data=True)
    assert rep.data == data and rep.sha256_ok and rep.bytes_repaired == 0


def test_h264_with_compression_and_save(tmp):
    s = Settings(1280, 720, 15, 8, 2, False, 32, 30, "mp4-h264", "high", "zlib")
    data = b"The quick brown fox. " * 20000 + rand(50_000)
    out = os.path.join(tmp, "v.mp4")
    encode_bytes("story.txt", data, out, s)
    rep = decode_video(out, tmp)
    assert rep.sha256_ok and rep.name == "story.txt"
    with open(rep.output, "rb") as f:
        assert f.read() == data


def _lossless_cells(**kw):
    # 1-bit cells in a lossless file make frame-level edits exact, so these tests
    # isolate the frame bookkeeping from compression noise.
    return Settings(640, 360, 10, 4, 1, False, 64, 40, "mkv-ffv1", compression="none", **kw)


def test_dropped_frames_are_rebuilt(tmp):
    s = _lossless_cells()
    data = rand(160_000)
    src = os.path.join(tmp, "v.mkv")
    rep0 = encode_bytes("a.bin", data, src, s)
    assert rep0.frames >= 30
    cut = os.path.join(tmp, "cut.mkv")
    # drop frames 7 and 23
    _ffmpeg("-i", src, "-vf", "select='not(eq(n\\,7)+eq(n\\,23))'", "-fps_mode", "passthrough",
            "-c:v", "ffv1", "-pix_fmt", "yuv420p", *ffmpeg_io.COLOR_TAGS, cut)
    rep = decode_video(cut, keep_data=True)
    assert rep.frames_missing == 2
    assert rep.data == data and rep.sha256_ok


def test_repeated_frames_are_ignored(tmp):
    s = _lossless_cells()
    data = rand(60_000)
    src = os.path.join(tmp, "v.mkv")
    encode_bytes("a.bin", data, src, s)
    dup = os.path.join(tmp, "dup.mkv")
    _ffmpeg("-i", src, "-vf", "fps=30", "-c:v", "ffv1", "-pix_fmt", "yuv420p", *ffmpeg_io.COLOR_TAGS, dup)
    rep = decode_video(dup, keep_data=True)
    assert rep.duplicate_frames > 0
    assert rep.data == data


def test_rescaled_copy_still_decodes(tmp):
    s = Settings(1280, 720, 10, 8, 1, False, 32, 30, "mp4-h264", "high", "none")
    data = rand(40_000)
    src = os.path.join(tmp, "v.mp4")
    encode_bytes("a.bin", data, src, s)
    big = os.path.join(tmp, "big.mp4")
    _ffmpeg("-i", src, "-vf", "scale=1920:1080", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
            *ffmpeg_io.COLOR_TAGS, big)
    rep = decode_video(big, keep_data=True)
    assert rep.video.width == 1920
    assert rep.data == data


def test_not_a_data_video(tmp):
    out = os.path.join(tmp, "plain.mp4")
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360:rate=10:duration=1", "-pix_fmt", "yuv420p", out)
    with pytest.raises(ValueError):
        decode_video(out)


def test_8k_header_and_frame():
    lay = Layout(Settings(width=7680, height=4320, block=16, luma_bits=2))
    payload = RNG.integers(0, 256, lay.capacity, dtype=np.uint8)
    Y, U, V = lay.render(payload, 9, lay.pack_header(9, 77, 4))
    h = read_header(Y)
    assert (h.width, h.height, h.frame) == (7680, 4320, 9)
    assert (lay.read_payload(Y, U, V, 9) == payload).all()


# ------------------------------------------------------------------ command line
def test_verify_checks_a_video_without_writing_the_file(tmp, capsys):
    video = os.path.join(tmp, "v.mkv")
    encode_bytes("notes.txt", rand(5_000), video, _lossless_cells())
    assert cli.main(["verify", video]) == 0
    assert os.listdir(tmp) == ["v.mkv"]
    out = capsys.readouterr().out
    assert "OK: notes.txt can be recovered" in out and "5,000 bytes" in out and "checksum matches" in out


def test_verify_fails_on_a_video_that_holds_no_file(tmp, capsys):
    video = os.path.join(tmp, "plain.mp4")
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360:rate=10:duration=1", "-pix_fmt", "yuv420p", video)
    assert cli.main(["verify", video]) == 2
    assert os.listdir(tmp) == ["plain.mp4"]
    assert "Error:" in capsys.readouterr().err


# ------------------------------------------------------------------ desktop app
@pytest.fixture
def decode_page(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from data2video import gui
    app = widgets.QApplication.instance() or widgets.QApplication([])
    page = gui.DecodePage()
    yield page, app
    page.deleteLater()


def _finish(page, app):
    end = time.time() + 60
    while page.task is not None and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert page.task is None


def test_app_check_only_reports_without_saving(tmp, decode_page):
    page, app = decode_page
    video = os.path.join(tmp, "v.mkv")
    encode_bytes("notes.txt", rand(5_000), video, _lossless_cells())
    assert not page.check_btn.isEnabled()
    page.set_video(video)
    page.check_btn.click()
    assert not page.go.isEnabled() and not page.check_btn.isEnabled()
    _finish(page, app)
    assert os.listdir(tmp) == ["v.mkv"]
    assert page.name.text() == "notes.txt"
    assert page.chip.text() == "Recoverable"
    assert "Nothing was saved" in page.detail.text()
    assert page.reveal_btn.isHidden()
    assert page.go.isEnabled() and page.check_btn.isEnabled()


def test_app_recover_still_saves_the_file(tmp, decode_page):
    page, app = decode_page
    video = os.path.join(tmp, "v.mkv")
    encode_bytes("notes.txt", rand(5_000), video, _lossless_cells())
    page.set_video(video)
    page.go.click()
    _finish(page, app)
    assert sorted(os.listdir(tmp)) == ["notes.txt", "v.mkv"]
    assert page.chip.text() == "Exact copy"
    assert not page.reveal_btn.isHidden()
