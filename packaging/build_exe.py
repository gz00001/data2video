r"""Build dist/Data2Video.exe: one standalone file, Python and ffmpeg included.

    .venv\Scripts\pip install pyinstaller
    .venv\Scripts\python packaging\build_exe.py
"""

import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build")
sys.path.insert(0, ROOT)


def make_icon(path):
    """Multi-size .ico with PNG images inside, drawn by the app's own icon painter."""
    from PySide6 import QtCore, QtGui

    app = QtGui.QGuiApplication.instance() or QtGui.QGuiApplication([])
    from data2video.gui import icon_image

    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        icon_image(size).save(buf, "PNG")
        images.append((size, bytes(buf.data())))
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, png in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(blobs))
        blobs += png
    with open(path, "wb") as f:
        f.write(header + entries + blobs)
    del app


def version_file(path):
    from data2video import __version__

    nums = tuple(int(x) for x in __version__.split(".")) + (0,)
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'Data2Video'),
      StringStruct('ProductName', 'Data2Video'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('ProductVersion', '{__version__}'),
      StringStruct('OriginalFilename', 'Data2Video.exe'),
      StringStruct('LegalCopyright', 'MIT License')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def main():
    import PyInstaller.__main__

    os.makedirs(BUILD, exist_ok=True)
    icon = os.path.join(BUILD, "Data2Video.ico")
    ver = os.path.join(BUILD, "version.txt")
    make_icon(icon)
    version_file(ver)
    PyInstaller.__main__.run([
        os.path.join(ROOT, "packaging", "app_entry.py"),
        "--name", "Data2Video",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--icon", icon,
        "--version-file", ver,
        "--paths", ROOT,
        "--collect-binaries", "imageio_ffmpeg",
        "--exclude-module", "tkinter",
        "--exclude-module", "pytest",
        "--exclude-module", "PyInstaller",
        "--distpath", os.path.join(ROOT, "dist"),
        "--workpath", os.path.join(BUILD, "pyinstaller"),
        "--specpath", BUILD,
    ])
    exe = os.path.join(ROOT, "dist", "Data2Video.exe")
    print(f"\nBuilt {exe} ({os.path.getsize(exe) / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
