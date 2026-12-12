"""Starting points, each checked with the YouTube survival test (worst case)."""

from .layout import Settings

PRESETS = {
    "yt-720": (
        "YouTube, downloaded from Studio (720p)",
        "YouTube Studio only lets you download your own uploads at 720p, so this uploads at 720p. "
        "About 30 KB of file per second of video (1.8 MB a minute).",
        Settings(1280, 720, 10, 8, 2, False, 32, 30, "mp4-h264", "high", "zlib"),
    ),
    "yt-1080": (
        "YouTube 1080p (full-quality download)",
        "About 68 KB of file per second. Needs the 1080p stream back, which Studio's download button doesn't give.",
        Settings(1920, 1080, 10, 8, 2, False, 32, 30, "mp4-h264", "high", "zlib"),
    ),
    "yt-4k": (
        "YouTube 4K (full-quality download)",
        "About 410 KB of file per second. Needs the 4K stream back, which Studio's download button doesn't give.",
        Settings(3840, 2160, 15, 8, 2, False, 32, 30, "mp4-h264", "high", "zlib"),
    ),
    "yt-4k-dense": (
        "YouTube 4K, denser",
        "About 1.5x the 4K data rate, but uses more of the repair budget. Test before trusting it.",
        Settings(3840, 2160, 15, 8, 3, False, 48, 30, "mp4-h264", "high", "zlib"),
    ),
    "yt-8k": (
        "YouTube 8K (full-quality download)",
        "About 510 KB of file per second, the most of the YouTube presets. Runs at 5 frames a second "
        "with extra repair data, since 8K breaks down at higher frame rates. YouTube doesn't publish its "
        "8K bitrates, so this is checked against an estimate. Needs the 8K stream back, which Studio's "
        "download button doesn't give.",
        Settings(7680, 4320, 5, 8, 2, False, 48, 30, "mp4-h264", "high", "zlib"),
    ),
    "lossless": (
        "Lossless archive (not for YouTube)",
        "Raw bytes in every pixel, stored with FFV1. About 90% efficient, but any lossy re-encode destroys it.",
        Settings(1920, 1080, 30, 1, 8, True, 8, 30, "mkv-ffv1", "high", "zlib"),
    ),
}

DEFAULT = "yt-720"


def match(s: Settings):
    for key, (_, _, p) in PRESETS.items():
        if p == s:
            return key
    return None
