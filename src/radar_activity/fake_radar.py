"""Synthetic TI frame generator (OOB demo and vital-signs lab) for tests and
offline development.

Frames are built from the same constants the parser uses, so they test the
parser's logic, not the constants themselves. Only real captures can confirm
FRAME_HEADER_LEN and the other assumptions in ``tlv_parser``.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Iterator, Sequence

from radar_activity.tlv_parser import (
    _HEADER_STRUCT,
    COMPRESSED_POINT_STRUCT,
    FRAME_HEADER_LEN,
    MAGIC_WORD,
    PACKET_ALIGN,
    POINT_STRUCT,
    POINT_UNIT_STRUCT,
    TLV_COMPRESSED_POINTS,
    TLV_DETECTED_POINTS,
    TLV_HEADER_STRUCT,
    TLV_PRESENCE,
    TLV_TARGET_HEIGHT,
    TLV_TARGET_INDEX,
    TLV_TARGET_LIST,
    TLV_VITAL_SIGNS,
    DetectedPoint,
    Tlv,
)
from radar_activity.tracking import (
    HEIGHT_STRUCT,
    PRESENCE_STRUCT,
    TARGET_STRUCT,
    VITALS_STRUCT,
    Target,
    TargetHeight,
    VitalSigns,
)

DEFAULT_VERSION = 0x03060000  # SDK 3.6.0.0, illustrative only
DEFAULT_PLATFORM = 0x000A6843


def encode_tlv(tlv_type: int, payload: bytes) -> bytes:
    return TLV_HEADER_STRUCT.pack(tlv_type, len(payload)) + payload


def encode_points(points: Iterable[DetectedPoint]) -> bytes:
    return b"".join(POINT_STRUCT.pack(p.x, p.y, p.z, p.velocity) for p in points)


def build_frame(
    frame_number: int,
    points: Sequence[DetectedPoint] = (),
    extra_tlvs: Sequence[Tlv] = (),
    *,
    header_len: int = FRAME_HEADER_LEN,
    pad: bool = True,
    time_cpu_cycles: int = 0,
    sub_frame_number: int = 0,
    num_detected_obj: int | None = None,
    total_len: int | None = None,
) -> bytes:
    """Encode one frame. A points TLV is included only if ``points`` is non-empty.

    ``total_len`` overrides the header's total_packet_len (the frame itself is
    not cut or padded to match), to simulate firmware that gets it wrong.
    """
    body = b""
    num_tlvs = 0
    if points:
        body += encode_tlv(TLV_DETECTED_POINTS, encode_points(points))
        num_tlvs += 1
    for tlv in extra_tlvs:
        body += encode_tlv(tlv.type, tlv.payload)
        num_tlvs += 1

    total = header_len + len(body)
    if pad:
        total += -total % PACKET_ALIGN
    header = _HEADER_STRUCT.pack(
        DEFAULT_VERSION,
        total if total_len is None else total_len,
        DEFAULT_PLATFORM,
        frame_number,
        time_cpu_cycles,
        len(points) if num_detected_obj is None else num_detected_obj,
        num_tlvs,
        sub_frame_number,
    )
    header += bytes(header_len - FRAME_HEADER_LEN)  # unknown extra header bytes
    frame = MAGIC_WORD + header + body
    return frame + bytes(total - len(frame))


class FakeRadar:
    """Deterministic stream of synthetic frames with random point clouds."""

    def __init__(self, seed: int = 0, max_points: int = 20, header_len: int = FRAME_HEADER_LEN):
        self.rng = random.Random(seed)
        self.max_points = max_points
        self.header_len = header_len
        self.frame_number = 0

    def random_points(self) -> list[DetectedPoint]:
        r = self.rng
        n = r.randint(0, self.max_points)
        # Round-trip through float32 so values compare equal after parsing.
        return [
            DetectedPoint(
                *POINT_STRUCT.unpack(
                    POINT_STRUCT.pack(
                        r.uniform(-3, 3), r.uniform(0.2, 6), r.uniform(-1, 2), r.uniform(-2, 2)
                    )
                )
            )
            for _ in range(n)
        ]

    def next_frame(self) -> tuple[bytes, list[DetectedPoint]]:
        """Return (encoded frame, the points it contains)."""
        self.frame_number += 1
        points = self.random_points()
        raw = build_frame(
            self.frame_number,
            points,
            header_len=self.header_len,
            time_cpu_cycles=self.frame_number * 1_000_000,
        )
        return raw, points

    def frames(self, count: int) -> Iterator[tuple[bytes, list[DetectedPoint]]]:
        for _ in range(count):
            yield self.next_frame()


# --- vital-signs lab TLVs ------------------------------------------------------
# Formats from TI's docs (see tracking.py). Like the OOB encoders above, these
# share the parser's structs, so they test parsing logic, not the formats.


def encode_compressed_points(
    points: Iterable[tuple[int, int, int, int, int]],
    units: tuple[float, float, float, float, float] = (0.01, 0.01, 0.01, 0.01, 0.1),
) -> bytes:
    """``points``: raw (elevation, azimuth, doppler, range, snr) integers; ``units``
    in the same order as TI's pointUnit (elevation, azimuth, doppler, range, snr)."""
    return POINT_UNIT_STRUCT.pack(*units) + b"".join(
        COMPRESSED_POINT_STRUCT.pack(*p) for p in points
    )


def encode_targets(targets: Iterable[Target]) -> bytes:
    return b"".join(
        TARGET_STRUCT.pack(
            t.tid,
            t.x,
            t.y,
            t.z,
            t.vx,
            t.vy,
            t.vz,
            t.ax,
            t.ay,
            t.az,
            *([0.0] * 16),
            t.gating_gain,
            t.confidence,
        )
        for t in targets
    )


def encode_heights(heights: Iterable[TargetHeight]) -> bytes:
    return b"".join(HEIGHT_STRUCT.pack(h.tid, h.max_z, h.min_z) for h in heights)


def encode_presence(present: bool) -> bytes:
    return PRESENCE_STRUCT.pack(int(present))


def encode_vitals(v: VitalSigns) -> bytes:
    return VITALS_STRUCT.pack(
        v.target_id,
        v.range_bin,
        v.breathing_deviation,
        v.heart_rate,
        v.breathing_rate,
        *v.heart_waveform,
        *v.breathing_waveform,
    )


def make_target(
    tid: int = 0, x: float = 0.0, y: float = 2.0, z: float = 1.0, **kw: float
) -> Target:
    """A target with round dummy values; motion fields default to 0."""
    fields = dict(vx=0.0, vy=0.0, vz=0.0, ax=0.0, ay=0.0, az=0.0, gating_gain=1.0, confidence=1.0)
    fields.update(kw)
    return Target(tid, x, y, z, **fields)


def make_vitals(
    target_id: int = 0,
    heart_rate: float = 60.0,
    breathing_rate: float = 15.0,
    breathing_deviation: float = 0.5,
    range_bin: int = 24,
) -> VitalSigns:
    """Dummy round numbers, not physiological data."""
    return VitalSigns(
        target_id,
        range_bin,
        breathing_deviation,
        heart_rate,
        breathing_rate,
        (0.0,) * 15,
        (0.0,) * 15,
    )


def build_lab_frame(
    frame_number: int,
    *,
    targets: Sequence[Target] = (),
    compressed_points: bytes | None = None,
    target_index: bytes | None = None,
    heights: Sequence[TargetHeight] = (),
    presence: bool | None = None,
    vitals: Sequence[VitalSigns] = (),
    **build_kw: int | bool | None,
) -> bytes:
    """A frame as the lab would send it. A TLV is included only if given."""
    tlvs = []
    if compressed_points is not None:
        tlvs.append(Tlv(TLV_COMPRESSED_POINTS, compressed_points))
    if targets:
        tlvs.append(Tlv(TLV_TARGET_LIST, encode_targets(targets)))
    if target_index is not None:
        tlvs.append(Tlv(TLV_TARGET_INDEX, target_index))
    if heights:
        tlvs.append(Tlv(TLV_TARGET_HEIGHT, encode_heights(heights)))
    if presence is not None:
        tlvs.append(Tlv(TLV_PRESENCE, encode_presence(presence)))
    tlvs.extend(Tlv(TLV_VITAL_SIGNS, encode_vitals(v)) for v in vitals)
    return build_frame(frame_number, (), tlvs, **build_kw)  # type: ignore[arg-type]
