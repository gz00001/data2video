"""The byte stream that gets written into the video: a small header that names
the file and fingerprints it, then the (optionally compressed) file itself."""

from __future__ import annotations

import hashlib
import lzma
import struct
import zlib
from dataclasses import dataclass

MAGIC = b"D2VP"
VERSION = 1
_FIXED = struct.Struct(">4sBBHQQ32s")  # magic, version, compression, name len, size, stored len, sha256

COMPRESSION = {"none": 0, "zlib": 1, "lzma": 2}
COMPRESSION_LABELS = {
    "none": "Off",
    "zlib": "Fast (zlib)",
    "lzma": "Strong (LZMA, slower)",
}


@dataclass
class Unpacked:
    name: str
    data: bytes
    sha256_ok: bool
    compression: str
    stored_size: int


def compress(data: bytes, method: str) -> tuple[int, bytes]:
    if method == "zlib":
        c = zlib.compress(data, 6)
    elif method == "lzma":
        c = lzma.compress(data, preset=6)
    else:
        return 0, data
    if len(c) >= len(data):
        return 0, data  # didn't help: store as-is
    return COMPRESSION[method], c


def build(name: str, data: bytes, compression: str = "zlib") -> bytes:
    code, stored = compress(data, compression)
    raw_name = name.encode("utf-8")[:1024]
    head = _FIXED.pack(MAGIC, VERSION, code, len(raw_name), len(data), len(stored), hashlib.sha256(data).digest())
    return head + raw_name + stored


def header_size(name: str) -> int:
    return _FIXED.size + min(len(name.encode("utf-8")), 1024)


def parse(buf: bytes) -> Unpacked:
    if len(buf) < _FIXED.size:
        raise ValueError("stream too short to hold a file")
    magic, ver, code, nlen, size, slen, digest = _FIXED.unpack_from(buf)
    if magic != MAGIC:
        raise ValueError("this video doesn't contain a Data2Video file (or it is too damaged)")
    if ver != VERSION:
        raise ValueError(f"made by an unsupported Data2Video version ({ver})")
    start = _FIXED.size + nlen
    name = buf[_FIXED.size : start].decode("utf-8", errors="replace")
    stored = buf[start : start + slen]
    if len(stored) < slen:
        raise ValueError("the video ends before the file does")
    method = {v: k for k, v in COMPRESSION.items()}.get(code, "none")
    if code == 1:
        data = zlib.decompress(stored)
    elif code == 2:
        data = lzma.decompress(stored)
    else:
        data = bytes(stored)
    ok = len(data) == size and hashlib.sha256(data).digest() == digest
    return Unpacked(name=name, data=data, sha256_ok=ok, compression=method, stored_size=slen)
