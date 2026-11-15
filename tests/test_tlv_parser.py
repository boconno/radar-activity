import struct

import pytest

from radar_activity.fake_radar import FakeRadar, build_frame
from radar_activity.tlv_parser import (
    FRAME_HEADER_LEN,
    MAGIC_WORD,
    BadMagicError,
    CorruptFrameError,
    DetectedPoint,
    FrameStream,
    Tlv,
    TruncatedFrameError,
    parse_frame,
    parse_header,
)

POINTS = [DetectedPoint(1.0, 2.0, 0.5, -0.25), DetectedPoint(-1.5, 3.0, 0.0, 1.0)]

# Byte offsets of header fields (after the 8-byte magic word).
OFF_TOTAL_LEN = 12
OFF_NUM_OBJ = 28
OFF_NUM_TLVS = 32


def patch_u32(buf: bytes, offset: int, value: int) -> bytes:
    b = bytearray(buf)
    struct.pack_into("<I", b, offset, value)
    return bytes(b)


def test_header_len_constant():
    assert FRAME_HEADER_LEN == 40


def test_round_trip():
    raw = build_frame(7, POINTS)
    frame = parse_frame(raw)
    assert frame.header.frame_number == 7
    assert frame.header.num_detected_obj == 2
    assert frame.header.total_packet_len == len(raw)
    assert len(raw) % 32 == 0
    assert frame.points == POINTS


def test_first_tlv_starts_at_header_len():
    raw = build_frame(1, POINTS, pad=False)
    tlv_type, length = struct.unpack_from("<II", raw, FRAME_HEADER_LEN)
    assert (tlv_type, length) == (1, 16 * len(POINTS))


def test_empty_frame():
    frame = parse_frame(build_frame(1, []))
    assert frame.points == []
    assert frame.tlvs == []


def test_unknown_tlvs_kept_raw():
    extra = [Tlv(7, b"\x01\x02\x03\x04"), Tlv(1000, b"")]
    frame = parse_frame(build_frame(1, POINTS, extra))
    assert [t.type for t in frame.tlvs] == [1, 7, 1000]
    assert frame.tlvs[1].payload == b"\x01\x02\x03\x04"
    assert frame.points == POINTS


def test_header_len_override_44():
    raw = build_frame(3, POINTS, header_len=44)
    # Misreading a 44-byte header as 40 shifts every TLV by 4 bytes. The
    # telltale sign in real data: a first TLV of type 0 and no points.
    wrong = parse_frame(raw)
    assert wrong.tlvs[0].type == 0
    assert wrong.points == []
    frame = parse_frame(raw, header_len=44)
    assert frame.points == POINTS
    assert frame.header.extra == bytes(4)


def test_header_len_below_known_fields_rejected():
    with pytest.raises(ValueError):
        parse_frame(build_frame(1, POINTS), header_len=36)


def test_fake_radar_many_frames():
    for raw, points in FakeRadar(seed=42).frames(200):
        assert parse_frame(raw).points == points


@pytest.mark.parametrize("cut", [0, 4, 8, 20, FRAME_HEADER_LEN, FRAME_HEADER_LEN + 4, -1])
def test_truncated(cut):
    raw = build_frame(1, POINTS)
    with pytest.raises(TruncatedFrameError):
        parse_frame(raw[:cut])


def test_bad_magic():
    raw = bytearray(build_frame(1, POINTS))
    raw[0] ^= 0xFF
    with pytest.raises(BadMagicError):
        parse_frame(bytes(raw))


def test_total_len_smaller_than_header():
    raw = patch_u32(build_frame(1, POINTS), OFF_TOTAL_LEN, 10)
    with pytest.raises(CorruptFrameError):
        parse_header(raw)


def test_tlv_length_past_end():
    raw = bytearray(build_frame(1, POINTS))
    struct.pack_into("<I", raw, FRAME_HEADER_LEN + 4, 10_000)
    with pytest.raises(CorruptFrameError):
        parse_frame(bytes(raw))


def test_num_tlvs_too_large():
    raw = patch_u32(build_frame(1, POINTS, pad=False), OFF_NUM_TLVS, 5)
    with pytest.raises(CorruptFrameError):
        parse_frame(raw)


def test_points_payload_not_multiple_of_16():
    raw = build_frame(1, [], [Tlv(1, bytes(20))])
    with pytest.raises(CorruptFrameError, match="multiple of 16"):
        parse_frame(raw)


def test_point_count_mismatch():
    raw = patch_u32(build_frame(1, POINTS), OFF_NUM_OBJ, 3)
    with pytest.raises(CorruptFrameError, match="3 points"):
        parse_frame(raw)


# --- FrameStream -----------------------------------------------------------


def test_stream_byte_by_byte_with_garbage():
    radar = FakeRadar(seed=1)
    frames = list(radar.frames(10))
    data = b"\xde\xad\xbe\xef" * 5 + b"".join(raw for raw, _ in frames)
    stream = FrameStream()
    out = []
    for i in range(len(data)):
        out += stream.feed(data[i : i + 1])
    assert [f.points for f in out] == [pts for _, pts in frames]
    assert stream.dropped_bytes == 20
    assert stream.corrupt_frames == 0


def test_stream_skips_corrupt_frame_and_resyncs():
    good1 = build_frame(1, POINTS)
    bad = bytearray(build_frame(2, POINTS))
    struct.pack_into("<I", bad, FRAME_HEADER_LEN + 4, 9_999)  # bad TLV length
    good3 = build_frame(3, POINTS)
    stream = FrameStream()
    out = stream.feed(good1 + bytes(bad) + good3)
    assert [f.header.frame_number for f in out] == [1, 3]
    assert stream.corrupt_frames == 1


def test_stream_recovers_from_truncated_frame():
    good1 = build_frame(1, POINTS)
    partial = build_frame(2, POINTS)[:30]  # header cut off mid-way
    good3 = build_frame(3, POINTS)
    stream = FrameStream()
    out = stream.feed(good1 + partial + good3)
    assert [f.header.frame_number for f in out] == [1, 3]


def test_stream_magic_split_across_chunks():
    raw = build_frame(1, POINTS)
    stream = FrameStream()
    assert stream.feed(b"junk" + raw[:3]) == []
    assert [f.header.frame_number for f in stream.feed(raw[3:])] == [1]


def test_stream_ignores_magic_word_without_valid_header():
    stream = FrameStream()
    out = stream.feed(MAGIC_WORD + bytes(32) + build_frame(5, POINTS))
    assert [f.header.frame_number for f in out] == [5]
    assert stream.corrupt_frames == 1
