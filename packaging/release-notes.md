Turn any file into a video that survives YouTube, and back.

**Download `Data2Video.exe` below and double-click it.** Python and ffmpeg are inside, so there's nothing else to install. It takes a few seconds to open while it unpacks.

The exe isn't code-signed yet, so Windows may warn you:

- **"Windows protected your PC"** (SmartScreen): click **More info**, then **Run anyway**.
- **"Smart App Control blocked an app"**: Smart App Control doesn't allow unsigned apps, so the exe can't run on that PC. Use the source version instead (see the README): download the code and double-click `Data2Video.bat`.

This build was tested on a clean Windows machine by GitHub Actions: it encodes and decodes a file inside the packaged app before it's published.

What's in it:
- Presets checked against a YouTube-style re-encode, from 720p (what YouTube Studio lets you download) up to 8K
- Format, resolution and frame rate dropdowns; sliders for block size, gray levels, repair data and spread
- An efficiency bar measured from real sample encodes, and a one-click YouTube survival test
- Lossless FFV1 archive mode at about 90% efficiency
