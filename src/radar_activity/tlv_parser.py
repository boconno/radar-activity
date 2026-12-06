"""Parser for TI mmWave UART output frames: the out-of-box (OOB) demo and the
Vital Signs With People Tracking lab. Both use the same frame header and TLV
header; the lab's own TLVs (targets, vital signs, ...) are decoded in
``tracking.py``. The lab's compressed point cloud (TLV 1020) is decoded here so
``Frame.points`` works for both firmwares.

Frame layout (all integers little-endian)::

    +--------------------+  offset 0
    | magic word (8 B)   |  02 01 04 03 06 05 08 07
    +--------------------+  offset 8
    | header fields      |  8 x uint32, see HEADER_FIELDS
    +--------------------+  offset FRAME_HEADER_LEN
    | TLV 0              |  8 B TLV header (type, length) + payload
    | TLV 1              |
    | ...                |
    +--------------------+
    | padding            |  OOB demo pads total_packet_len to a multiple of 32
    +--------------------+  offset total_packet_len

FORMAT CHECKS AGAINST REAL IWR6843AOP DATA (see docs/observed_board.md)
---------------------------------------------------------------------
1. VERIFIED 2026-11-21: ``FRAME_HEADER_LEN`` is 40. TI's prose says 44, but on
   the real board (SDK 3.6.2) 10/10 frames parsed cleanly at 40 and 0/10 at 44.
   The ``header_len`` override is kept for other firmware.
2. VERIFIED 2026-11-21: TLV ``length`` counts the payload only, not the 8-byte
   TLV header. Frames with five TLVs, including a range profile, parse with no
   leftover or overrun.
3. Detected-points TLV (type 1) is 16 bytes per point: float32 x, y, z (metres)
   and velocity (m/s), and its count matches ``num_detected_obj``. Checked
   2026-11-21 with a walking test: metres, y = out of the board's face,
   negative velocity = approaching. Which of x/z is horizontal isn't pinned
   down yet.
4. FROM TI'S DOCS, NOT YET SEEN ON THE BOARD: the lab's compressed point cloud
   (TLV 1020): five float32 units (elevation, azimuth, doppler, range, snr),
   then 8 bytes per point (int8 elevation, int8 azimuth, int16 doppler,
   uint16 range, uint16 snr), each multiplied by its unit. Angles in radians.
   Converted like TI's visualizer: x = r sin(az) cos(el), y = r cos(az)
   cos(el), z = r sin(el). These are SENSOR coordinates; unlike the lab's
   target list, they don't include ``sensorPosition``.
5. TI's visualizer skips its total_packet_len check for the vital-signs lab,
   so that field may not cover all TLVs there. ``FrameStream`` falls back to
   walking the TLVs when they run past total_packet_len, and counts it in
   ``length_mismatches``. Not yet seen on the board.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

MAGIC_WORD = bytes([0x02, 0x01, 0x04, 0x03, 0x06, 0x05, 0x08, 0x07])

# Header fields that follow the magic word, in order. Each is a uint32.
HEADER_FIELDS = (
    "version",
    "total_packet_len",
    "platform",
    "frame_number",
    "time_cpu_cycles",
    "num_detected_obj",
    "num_tlvs",
    "sub_frame_number",
)
_HEADER_STRUCT = struct.Struct("<" + "I" * len(HEADER_FIELDS))

# Full frame header size in bytes, INCLUDING the 8-byte magic word:
#   8 (magic) + 8 fields * 4 bytes = 40.
# TI documentation states 44. VERIFIED 40 on the real board, 2026-11-21: 10/10
# captured frames parse cleanly at 40 and 0/10 at 44 (docs/observed_board.md).
FRAME_HEADER_LEN = len(MAGIC_WORD) + _HEADER_STRUCT.size  # == 40
assert FRAME_HEADER_LEN == 40

TLV_HEADER_STRUCT = struct.Struct("<II")  # type, length (payload bytes only)
TLV_HEADER_LEN = TLV_HEADER_STRUCT.size  # == 8

PACKET_ALIGN = 32  # OOB demo pads total_packet_len to a multiple of this
MAX_FRAME_LEN = 1 << 16  # sanity cap on total_packet_len when resyncing a stream

TLV_DETECTED_POINTS = 1
POINT_STRUCT = struct.Struct("<4f")  # x, y, z, velocity
POINT_LEN = POINT_STRUCT.size  # == 16

# Vital Signs With People Tracking lab TLV types (TI's
# Understanding_UART_Data_Output_Format and tlv_defines.py, Radar Toolbox 4.30).
TLV_TARGET_LIST = 1010
TLV_TARGET_INDEX = 1011
TLV_TARGET_HEIGHT = 1012
TLV_COMPRESSED_POINTS = 1020
TLV_PRESENCE = 1021
TLV_VITAL_SIGNS = 1040
POINT_TLV_TYPES = frozenset({TLV_DETECTED_POINTS, TLV_COMPRESSED_POINTS})

POINT_UNIT_STRUCT = struct.Struct("<5f")  # elevation, azimuth, doppler, range, snr units
COMPRESSED_POINT_STRUCT = struct.Struct("<bbhHH")  # elevation, azimuth, doppler, range, snr


class FrameError(ValueError):
    """Base class for frame parsing errors."""


class TruncatedFrameError(FrameError):
    """The buffer ends before the frame does. More bytes may fix this."""


class BadMagicError(FrameError):
    """The buffer does not start with the magic word."""


class CorruptFrameError(FrameError):
    """The frame is complete but internally inconsistent."""


class LengthMismatchError(CorruptFrameError):
    """A TLV runs past total_packet_len. ``FrameStream`` retries these by walking the TLVs."""


@dataclass(frozen=True, slots=True)
class FrameHeader:
    version: int
    total_packet_len: int
    platform: int
    frame_number: int
    time_cpu_cycles: int
    num_detected_obj: int
    num_tlvs: int
    sub_frame_number: int
    extra: bytes = b""  # bytes between the known fields and header_len


@dataclass(frozen=True, slots=True)
class DetectedPoint:
    x: float
    y: float
    z: float
    velocity: float
    snr: float | None = None  # only the lab's compressed points carry SNR


@dataclass(frozen=True, slots=True)
class Tlv:
    type: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class Frame:
    header: FrameHeader
    points: list[DetectedPoint] = field(default_factory=list)
    tlvs: list[Tlv] = field(default_factory=list)  # all TLVs, raw, in order
    tlv_end: int = 0  # offset just past the last TLV

    @property
    def length(self) -> int:
        """Bytes this frame occupies in the stream (TLVs plus any padding)."""
        return max(self.header.total_packet_len, self.tlv_end)

    @property
    def length_mismatch(self) -> bool:
        """True if the TLVs run past total_packet_len (seen only via the fallback)."""
        return self.tlv_end > self.header.total_packet_len


def _check_header_len(header_len: int) -> None:
    if header_len < FRAME_HEADER_LEN:
        raise ValueError(f"header_len must be >= {FRAME_HEADER_LEN}, got {header_len}")


def parse_header(buf: bytes, header_len: int = FRAME_HEADER_LEN) -> FrameHeader:
    """Parse the frame header at the start of ``buf``."""
    _check_header_len(header_len)
    if len(buf) < len(MAGIC_WORD):
        raise TruncatedFrameError(f"need {len(MAGIC_WORD)} bytes for magic, have {len(buf)}")
    if buf[: len(MAGIC_WORD)] != MAGIC_WORD:
        raise BadMagicError(f"bad magic word: {bytes(buf[:8]).hex()}")
    if len(buf) < header_len:
        raise TruncatedFrameError(f"need {header_len} bytes for header, have {len(buf)}")
    values = _HEADER_STRUCT.unpack_from(buf, len(MAGIC_WORD))
    header = FrameHeader(*values, extra=bytes(buf[FRAME_HEADER_LEN:header_len]))
    if header.total_packet_len < header_len:
        raise CorruptFrameError(
            f"total_packet_len {header.total_packet_len} is smaller than header ({header_len})"
        )
    return header


def parse_points(payload: bytes) -> list[DetectedPoint]:
    """Decode a type-1 (detected points) TLV payload."""
    if len(payload) % POINT_LEN:
        raise CorruptFrameError(
            f"detected-points payload length {len(payload)} is not a multiple of {POINT_LEN}"
        )
    return [DetectedPoint(*p) for p in POINT_STRUCT.iter_unpack(payload)]


def parse_compressed_points(payload: bytes) -> list[DetectedPoint]:
    """Decode a type-1020 (lab compressed point cloud) payload into sensor x/y/z."""
    if not payload:
        return []
    unit_len = POINT_UNIT_STRUCT.size
    if len(payload) < unit_len or (len(payload) - unit_len) % COMPRESSED_POINT_STRUCT.size:
        raise CorruptFrameError(
            f"compressed-points payload length {len(payload)} is not {unit_len} + "
            f"a multiple of {COMPRESSED_POINT_STRUCT.size}"
        )
    el_u, az_u, dop_u, rng_u, snr_u = POINT_UNIT_STRUCT.unpack_from(payload)
    points = []
    for el_i, az_i, dop_i, rng_i, snr_i in COMPRESSED_POINT_STRUCT.iter_unpack(payload[unit_len:]):
        r, az, el = rng_i * rng_u, az_i * az_u, el_i * el_u
        points.append(
            DetectedPoint(
                x=r * math.sin(az) * math.cos(el),
                y=r * math.cos(az) * math.cos(el),
                z=r * math.sin(el),
                velocity=dop_i * dop_u,
                snr=snr_i * snr_u,
            )
        )
    return points


def parse_frame(
    buf: bytes, header_len: int = FRAME_HEADER_LEN, *, trust_total_len: bool = True
) -> Frame:
    """Parse exactly one frame starting at ``buf[0]``.

    ``buf`` may contain trailing bytes after the frame; they are ignored. Use
    ``FrameStream`` when reading a continuous byte stream.

    With ``trust_total_len=False`` the TLVs may run past total_packet_len; the
    frame then ends after its last TLV. They may not cross the next magic word
    in ``buf`` (or MAX_FRAME_LEN), so a corrupt TLV length can't swallow the
    following frame.
    """
    header = parse_header(buf, header_len)
    if trust_total_len:
        end = header.total_packet_len
        if len(buf) < end:
            raise TruncatedFrameError(f"frame needs {end} bytes, have {len(buf)}")
    else:
        next_magic = buf.find(MAGIC_WORD, len(MAGIC_WORD))
        end = next_magic if next_magic >= 0 else MAX_FRAME_LEN

    def need(upto: int, what: str) -> None:
        if upto > end:
            err = LengthMismatchError if trust_total_len else CorruptFrameError
            raise err(f"{what} runs past frame end {end}")
        if upto > len(buf):
            raise TruncatedFrameError(f"{what} needs {upto} bytes, have {len(buf)}")

    tlvs: list[Tlv] = []
    points: list[DetectedPoint] = []
    offset = header_len
    for i in range(header.num_tlvs):
        need(offset + TLV_HEADER_LEN, f"TLV {i} header at offset {offset}")
        tlv_type, length = TLV_HEADER_STRUCT.unpack_from(buf, offset)
        offset += TLV_HEADER_LEN
        need(offset + length, f"TLV {i} (type {tlv_type}) length {length}")
        payload = bytes(buf[offset : offset + length])
        offset += length
        tlvs.append(Tlv(tlv_type, payload))
        if tlv_type == TLV_DETECTED_POINTS:
            points.extend(parse_points(payload))
        elif tlv_type == TLV_COMPRESSED_POINTS:
            points.extend(parse_compressed_points(payload))

    if any(t.type == TLV_DETECTED_POINTS for t in tlvs) and len(points) != header.num_detected_obj:
        raise CorruptFrameError(
            f"header says {header.num_detected_obj} points, TLV contains {len(points)}"
        )
    return Frame(header=header, points=points, tlvs=tlvs, tlv_end=offset)


class FrameStream:
    """Incremental frame extractor for a raw UART byte stream.

    Feed arbitrary chunks with ``feed``; complete frames are returned as they
    become available. Leading garbage and corrupt frames are skipped by
    resynchronising on the next magic word. ``dropped_bytes`` and
    ``corrupt_frames`` count what was discarded. A frame whose TLVs run past
    total_packet_len is re-read by walking its TLVs and counted in
    ``length_mismatches`` (see note 5 in the module docstring).
    """

    def __init__(self, header_len: int = FRAME_HEADER_LEN, max_frame_len: int = MAX_FRAME_LEN):
        _check_header_len(header_len)
        self.header_len = header_len
        self.max_frame_len = max_frame_len
        self._buf = bytearray()
        self.dropped_bytes = 0
        self.corrupt_frames = 0
        self.length_mismatches = 0

    def _discard(self, n: int) -> None:
        del self._buf[:n]
        self.dropped_bytes += n

    def feed(self, data: bytes) -> list[Frame]:
        self._buf += data
        frames: list[Frame] = []
        while True:
            idx = self._buf.find(MAGIC_WORD)
            if idx < 0:
                # Keep a tail that could be the start of a split magic word.
                keep = len(MAGIC_WORD) - 1
                if len(self._buf) > keep:
                    self._discard(len(self._buf) - keep)
                return frames
            if idx:
                self._discard(idx)
            try:
                header = parse_header(self._buf, self.header_len)
                if header.total_packet_len > self.max_frame_len:
                    raise CorruptFrameError(f"total_packet_len {header.total_packet_len} too large")
                try:
                    frame = parse_frame(self._buf, self.header_len)
                except LengthMismatchError:
                    frame = parse_frame(self._buf, self.header_len, trust_total_len=False)
                    self.length_mismatches += 1
            except TruncatedFrameError:
                return frames  # wait for more data
            except FrameError:
                self.corrupt_frames += 1
                self._discard(1)  # step past this magic word and resync
                continue
            del self._buf[: frame.length]
            frames.append(frame)
