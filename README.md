# Data2Video

Turn any file into a video you can upload to YouTube (or anywhere else), then turn the video back into the exact original file.

A rebuild of [bfaure/Data2Video](https://github.com/bfaure/Data2Video), which turned files into black and white GIFs and stopped there. This version writes real video files (MP4, WebM, MKV, MOV), survives YouTube's re-encoding with Reed-Solomon error correction, and comes as a desktop app with every setting on a slider or dropdown.

![File to video](docs/screenshot-encode.png)

## What it does

- **File → Video.** Pick a file, pick a preset or tune the settings, and save a video.
- **Video → File.** Drop in the video (the one you made, or a copy downloaded back from YouTube) and get the file back. A SHA-256 fingerprint confirms it's byte-for-byte identical. **Check only** does the same read and tells you whether the file can be recovered, without saving it.
- **Efficiency bar.** Shows how many bytes of your file fit in each byte of video, measured by actually encoding sample frames with your settings, plus the video's length and size before you commit.
- **YouTube survival test.** Encodes two seconds of sample data, squeezes it under YouTube's bitrate ceiling, decodes it, and tells you how much of the repair budget the damage used.

![Video to file](docs/screenshot-decode.png)

## Getting the file back from YouTube

YouTube Studio only lets you download your own uploads at [720p or 360p](https://support.google.com/youtube/answer/56100). A video uploaded at 4K and downloaded at 720p has lost most of its blocks, and the 720p copy doesn't have the bitrate to carry 4K's data anyway. So the default preset uploads at 720p, which is what comes back.

If you have a way to get the full-resolution stream back, the 1080p, 4K and 8K presets carry 2×, 14× and 17× as much data per second.

The decoder doesn't care how the video got to it: each frame carries its own number and the settings it was made with. A copy at a different resolution is scaled back before reading, and missing or repeated frames are handled by the repair data.

## What survives YouTube

YouTube re-encodes every upload and caps the bitrate it serves: published figures put 1080p at roughly 2.5 to 5 Mbps and 4K at 15 to 25 Mbps ([YouTube's upload guide](https://support.google.com/youtube/answer/1722171), [Bitmovin's measurements](https://bitmovin.com/av1-4k-video-sd-bitrates/)). YouTube doesn't publish what it serves at 8K, which it streams only in AV1; third-party estimates run from about 20 to 50 Mbps, so the test assumes 20. A frame full of random blocks is about as hard to compress as video gets, so the cap, not the resolution, is what limits how much data fits.

The survival test stands in for YouTube with H.264 squeezed under the low end of those caps. YouTube's own VP9 and AV1 encoders are more efficient than that, so passing here is on the safe side. These are measured results (repair data 32 bytes per 255):

| Resolution, cap | Blocks | Levels | Color | fps | File data | Result |
|---|---|---|---|---|---|---|
| 720p, 1.3 Mbps | 8 px | 4 | no | 10 | 30 KB/s | passes, no repairs needed |
| 720p, 1.3 Mbps | 8 px | 4 | no | 15 | 46 KB/s | passes, 6% of repair budget |
| 720p, 1.3 Mbps | 8 px | 8 | no | 10 | 46 KB/s | passes, 12% |
| 720p, 1.3 Mbps | 6 px | 4 | no | 10 | 54 KB/s | **fails** |
| 1080p, 2.5 Mbps | 8 px | 2 | no | 10 | 34 KB/s | passes, no repairs |
| 1080p, 2.5 Mbps | 8 px | 4 | no | 10 | 68 KB/s | passes, no repairs |
| 1080p, 2.5 Mbps | 8 px | 2 | yes | 10 | 102 KB/s | **fails** |
| 1080p, 2.5 Mbps | 16 px | 4 | yes | 10 | 34 KB/s | passes, but used 100% |
| 4K, 15 Mbps | 8 px | 4 | no | 15 | 414 KB/s | passes, 6% |
| 4K, 15 Mbps | 8 px | 8 | no | 15 | 621 KB/s | passes, 19% |
| 4K, 15 Mbps | 8 px | 4 | no | 24 | 662 KB/s | **fails** |
| 4K, 15 Mbps | 8 px | 4 | yes | 15 | 828 KB/s | **fails** |
| 4K, 15 Mbps | 6 px | 4 | no | 15 | 737 KB/s | **fails** |
| 8K, 20 Mbps | 16 px | 4 | no | 15 | 414 KB/s | **fails** |
| 8K, 20 Mbps | 16 px | 8 | no | 15 | 621 KB/s | **fails** |
| 8K, 20 Mbps | 16 px | 4 | no | 20 | 552 KB/s | **fails** |
| 8K, 20 Mbps | 12 px | 4 | no | 10 | 491 KB/s | **fails** |
| 8K, 20 Mbps | 8 px | 4 | no | 5 | 553 KB/s | passes, but used 44% |
| 8K, 20 Mbps | 8 px | 4 | no | 4 | 442 KB/s | passes, 19% |
| 8K, 20 Mbps, repair data 48 | 8 px | 4 | no | 5 | 513 KB/s | passes, 29% (the 8K preset) |

Two things stand out:

- **Lower frame rates beat smaller blocks.** YouTube's ceiling is per second, so fewer frames per second means more bits for each frame. Every 30 fps setting with small blocks failed, and 8K only survived at 4 or 5 frames a second. Frame rate is a dropdown for this reason.
- **Color doesn't pay.** In theory color adds bits to every block. In practice, video stores color at a quarter of the brightness resolution (4:2:0) and compresses it harder, so the color bits cost more of YouTube's bitrate than they carry. Extra brightness levels doubled throughput where color failed outright. Color is still there as a checkbox, and works fine with lossless formats.

## Settings

| Setting | What it does |
|---|---|
| Format | MP4 · H.264 (YouTube's recommended upload), MP4 · H.265, WebM · VP9, MP4 · AV1, MKV · FFV1 (lossless), MOV · ProRes 422 HQ |
| Resolution | 480p to 8K |
| Frame rate | 5 to 60 fps |
| Upload quality | How much detail the uploaded file keeps (Maximum, High, Standard) |
| Block size | Pixels per data block, 1 to 16. Bigger survives compression better |
| Brightness levels | 2, 4 or 8 gray levels per block (1, 2 or 3 bits), or raw bytes for lossless formats |
| Use color | One more bit in each color channel per block |
| Compress file first | zlib or LZMA before encoding. Skipped automatically if it doesn't help |
| Repair data | Reed-Solomon bytes per 255-byte block. 32 fixes up to 16 bad bytes in every 255 |
| Spread across | Interleaves each block over this many frames, so a dropped frame or a smeared patch costs many blocks one byte each instead of wiping out a few |

The **Lossless archive** preset stores a raw byte in every pixel with FFV1 and comes out about 90% efficient. Any lossy re-encode destroys it, so it's for local storage, not YouTube.

## Download

**Windows:** grab `Data2Video.exe` from the [latest release](https://github.com/gz00001/data2video/releases/latest) and double-click it. Nothing else to install; Python and ffmpeg are inside. It takes a few seconds to open while it unpacks.

The exe isn't code-signed yet, so Windows may stop it:

- **"Windows protected your PC"** (SmartScreen): click **More info**, then **Run anyway**.
- **Blocked by Smart App Control** (on by default on some new Windows 11 PCs): Smart App Control doesn't allow unsigned apps and has no override, so use the source version below instead. `Data2Video.bat` runs the app through Python, which is signed.

Each release's exe is built and tested on a clean Windows machine by [GitHub Actions](.github/workflows/release.yml): it has to encode and decode a file inside the packaged app before it's published.

## Run from source

Needs Python 3.10 or newer. ffmpeg comes bundled through `imageio-ffmpeg`; a system ffmpeg on your PATH is used instead if there is one.

On Windows, double-click `Data2Video.bat`. The first run sets everything up.

Or by hand:

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m data2video.gui
```

There's a command line too:

```
python -m data2video encode report.pdf --preset yt-720
python -m data2video decode report.mp4
python -m data2video verify report.mp4          # can the file be recovered? Writes nothing
python -m data2video test --preset yt-4k          # YouTube survival test
python -m data2video info --preset lossless --file report.pdf
```

Tests: `python -m pytest tests`

Build the exe yourself:

```
.venv\Scripts\pip install pyinstaller
.venv\Scripts\python packaging\build_exe.py
```

It lands in `dist\Data2Video.exe`. `Data2Video.exe --selftest result.json` runs a small encode and decode inside the packaged app and writes the outcome to `result.json`.

## How it works

1. The file is packed with its name, size and SHA-256, optionally compressed, and cut into Reed-Solomon codewords.
2. Codewords are interleaved across a span of frames, then each frame's bytes are whitened so every frame looks like noise whatever the file holds.
3. Each frame gets a header strip (frame number and settings, with its own error correction), a calibration row showing every brightness level, then the data blocks. Frames are built directly in YUV 4:2:0, the format the codecs use, so nothing is lost to color conversion.
4. Decoding reads the header from whatever resolution it gets, scales back, measures each level from the calibration row, reads the blocks, then repairs and checks everything.

The byte-level format is in [docs/format.md](docs/format.md).

## Limits

- The whole file is held in memory while encoding and decoding, so very large files (several GB) need the RAM to match.
- YouTube doesn't promise to keep videos that are used as storage, and its processing can change at any time. Keep other copies of anything that matters, and re-run the survival test now and then.
- The survival test is a model of YouTube, not YouTube. Upload a small file and read it back before trusting it with a big one.

## License

MIT
