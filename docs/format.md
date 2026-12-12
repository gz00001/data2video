# Data2Video format, version 1

Everything a decoder needs to read a Data2Video video. All multi-byte integers are big-endian.

## 1. Package

The file is wrapped before it's encoded:

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `D2VP` |
| 4 | 1 | version (1) |
| 5 | 1 | compression: 0 none, 1 zlib, 2 LZMA (xz container) |
| 6 | 2 | name length *n* (UTF-8 bytes, at most 1024) |
| 8 | 8 | original size |
| 16 | 8 | stored size *s* |
| 24 | 32 | SHA-256 of the original file |
| 56 | *n* | file name |
| 56 + *n* | *s* | stored (possibly compressed) file |

Compression is skipped (code 0) when it doesn't make the data smaller.

## 2. Error correction and interleaving

- Reed-Solomon over GF(2^8), primitive polynomial `0x11d`, generator 2, first consecutive root 0. Codewords are RS(255, 255 − *nsym*), systematic: data first, then *nsym* parity bytes. *nsym* = 0 means no parity.
- The package is zero-padded to a whole number of codewords, *cw_total*.
- Codewords are grouped into segments of *cw_per_seg* codewords (the last one may be shorter). A segment with *m* codewords is written column by column: byte 0 of each of the *m* codewords, then byte 1 of each, up to byte 254. Segments follow one another.
- The resulting stream is cut into frames of *capacity* bytes (section 4). The last frame is zero-padded.

## 3. Whitening

Before a frame's *capacity* bytes are drawn, they are XORed with `SHAKE128("data2video/" || frame_number as 4 bytes)` truncated to *capacity* bytes.

## 4. Frame layout

Frames are 8-bit YUV 4:2:0, limited range (luma 16 to 235), tagged BT.709. Width and height are even.

**Header strip.** The top of the frame is a grid of 2 rows × 160 columns of square cells, each *W*/160 pixels wide (cell edges at `round(i * W / 160)`). Each cell is one bit, luma 235 for 1 and 16 for 0, read left to right then top to bottom, most significant bit first. The 320 bits are 40 bytes: 20 data bytes plus 20 bytes of RS(40, 20) parity (same field as above).

| Byte | Field |
|---|---|
| 0–1 | magic `DV` |
| 2 | version (1) |
| 3 | bits 0–1: luma bits per block (1–3; 0 = raw mode); bit 2: color |
| 4 | block size in pixels |
| 5–7 | low 12 bits of the width, then low 12 bits of the height |
| 8–10 | frame number |
| 11–14 | *cw_total* |
| 15 | *nsym* |
| 16–17 | *cw_per_seg* |
| 18 | frames per second |
| 19 | bits 0–1: width bits 12–13; bits 2–3: height bits 12–13 (so up to 16382 × 16382, e.g. 8K) |

Because the cells scale with the frame width, the header can be read at any resolution.

**Data area.** Starts at row *y0* = the header height rounded up to a multiple of 16. With block size *B*, there are `W // B` columns and `(H − y0) // B` rows of blocks. Leftover pixels are mid gray.

- **Calibration row** (first block row). Block *j* has luma level `j mod L`, Cb bit `(j // L) mod 2` and Cr bit `(j // 2L) mod 2`, where *L* is the number of luma levels. Decoders measure every level here and put their thresholds halfway between neighbors.
- **Data blocks** (every following row, left to right, top to bottom). The frame's bytes are expanded to bits, most significant first, and taken *b* at a time per block, where *b* = luma bits + 2 if color is on. The first luma-bits bits are a Gray-coded symbol: the block's level *ℓ* is the one with `ℓ ^ (ℓ >> 1)` equal to the symbol. Levels are `round(linspace(16, 235, L))`. With color on, the next bit sets Cb and the one after sets Cr, at 128 + 64 for 1 and 128 − 64 for 0, over the matching *B*/2 × *B*/2 area of the chroma planes (so *B* must be even).
- *capacity* = `floor(data_blocks × b / 8)` bytes.

**Raw mode** (luma bits field 0, block size 1, lossless formats only). Every luma pixel from row *y0* down is one byte, row by row. With color on, the chroma planes from row *y0*/2 down follow, Cb first then Cr. *capacity* is the total count of those pixels.

## 5. Decoding

1. Read frames at their own resolution until a header decodes. It gives the settings and *cw_total*.
2. Decode every frame, scaled to the original size if needed. Use each frame's own header for its number; if a header can't be read, assume it follows the previous frame. Skip repeated numbers.
3. Mark the bytes of frames that never arrived as erasures, undo the interleave, and run Reed-Solomon on every codeword whose parity doesn't match.
4. Parse the package, decompress, and compare against the SHA-256.
