"""Synthetic TI OOB-demo frame generator for tests and offline development.

Frames are built from the same constants the parser uses, so they test the
parser's logic, not the constants themselves. Only real captures can confirm
FRAME_HEADER_LEN and the other assumptions in ``tlv_parser``.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Iterator, Sequence

from radar_activity.tlv_parser import (
    _HEADER_STRUCT,
    FRAME_HEADER_LEN,
    MAGIC_WORD,
    POINT_STRUCT,
    TLV_DETECTED_POINTS,
    TLV_HEADER_STRUCT,
    DetectedPoint,
    Tlv,
)

DEFAULT_VERSION = 0x03060000  # SDK 3.6.0.0, illustrative only
DEFAULT_PLATFORM = 0x000A6843
PACKET_ALIGN = 32  # OOB demo pads frames to a multiple of 32 bytes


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
) -> bytes:
    """Encode one frame. A points TLV is included only if ``points`` is non-empty."""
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
        total,
        DEFAULT_PLATFORM,
        frame_number,
        time_cpu_cycles,
        len(points),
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
