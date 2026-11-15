# radar-activity

Python tools for reading a TI IWR6843AOP radar running TI's out-of-box (OOB)
demo. So far this is a parser for the demo's UART output frames and a fake
radar that produces synthetic frames for tests. Nothing here opens a serial port yet.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13.

```sh
uv sync                    # create .venv, install dev tools
uv run pytest              # run tests
uv run ruff check .        # lint
uv run ruff format --check .
```

## Layout

```
src/radar_activity/
  tlv_parser.py   # frame/TLV parser and FrameStream (resyncing byte-stream reader)
  fake_radar.py   # synthetic frame builder and FakeRadar generator
tests/
  test_tlv_parser.py
```

## Frame format

All integers are little-endian.

| Offset | Size | Field |
|---|---|---|
| 0  | 8 | magic word `02 01 04 03 06 05 08 07` |
| 8  | 4 | version |
| 12 | 4 | total_packet_len (whole frame, including header and padding) |
| 16 | 4 | platform |
| 20 | 4 | frame_number |
| 24 | 4 | time_cpu_cycles |
| 28 | 4 | num_detected_obj |
| 32 | 4 | num_tlvs |
| 36 | 4 | sub_frame_number |
| 40 | … | TLVs: `uint32 type`, `uint32 length` (payload bytes), payload |

Supported TLV: **type 1, detected points**. Each point is 16 bytes: four
float32s, x, y, z (m) and velocity (m/s). Other TLV types are kept as raw
`Tlv(type, payload)` entries in `Frame.tlvs`.

### Assumptions to check against real data

1. **Header size: `FRAME_HEADER_LEN = 40`** (in `tlv_parser.py`, magic word
   included). TI's docs say 44 bytes, but the fields they list add up to 40.
2. **TLV `length` counts only the payload**, not the 8-byte TLV header (SDK 3.x).
3. **The point count in TLV 1 matches `num_detected_obj`.** A mismatch raises
   `CorruptFrameError`.

### Verifying the header size

All parse functions take a `header_len=` override, so you can compare both
values on one real frame without editing code:

```python
from radar_activity.tlv_parser import parse_frame, FrameStream

raw = ...  # bytes of one captured frame, starting at the magic word
for n in (40, 44):
    try:
        f = parse_frame(raw, header_len=n)
        print(n, [t.type for t in f.tlvs], len(f.points), f.header.num_detected_obj)
    except Exception as e:
        print(n, "->", type(e).__name__, e)
```

The right value gives a first TLV type of `1` (when objects were detected), a
point count equal to `num_detected_obj`, and sensible coordinates. The wrong
value shifts every TLV by 4 bytes. That usually shows up as a type-0 TLV or a
`CorruptFrameError`. If 44 is right, any bytes after the 40 known ones appear
in `FrameHeader.extra`. In that case, change `FRAME_HEADER_LEN` and the test
that pins it.

## Errors

- `TruncatedFrameError`: the buffer ends before the frame does. More bytes may fix it.
- `BadMagicError`: the buffer doesn't start with the magic word.
- `CorruptFrameError`: the frame is complete but inconsistent (bad lengths, counts).

`FrameStream.feed(chunk)` accepts arbitrary chunks. It returns complete frames,
skips garbage and corrupt frames by resyncing on the next magic word, and
counts `dropped_bytes` and `corrupt_frames`.

## Not included

TI-provided files (SDK, firmware binaries, chirp `.cfg` files) are deliberately
kept out of the repo for now. `.gitignore` excludes `/ti/`, `/vendor/` and
`*.bin`. `data/` is also ignored.
