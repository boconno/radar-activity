"""Vital-signs lab TLVs: compressed points, length fallback, targets, vital signs.

All values are dummy round numbers, not physiological data or real board output.
"""

import math
import struct

import pytest
from fakes import FakeClock, FakeDataPort, chunked

from radar_activity.capture import inspect_capture, run_capture
from radar_activity.fake_radar import (
    build_frame,
    build_lab_frame,
    encode_compressed_points,
    make_target,
    make_vitals,
)
from radar_activity.tlv_parser import (
    TLV_PRESENCE,
    TLV_TARGET_LIST,
    TLV_VITAL_SIGNS,
    CorruptFrameError,
    DetectedPoint,
    FrameStream,
    LengthMismatchError,
    Tlv,
    parse_compressed_points,
    parse_frame,
)
from radar_activity.tracking import (
    STATUS_BREATHING,
    STATUS_LOW_BREATHING,
    STATUS_NO_PERSON,
    STATUS_UPDATING,
    LabOutput,
    TargetHeight,
    VitalsSmoother,
    decode_lab,
    is_lab_frame,
    lab_summary_lines,
    parse_presence,
    parse_targets,
    parse_vital_signs,
    targets_lines,
    vitals_lines,
    vitals_readings,
)

# --- compressed points (TLV 1020) ----------------------------------------------


def test_compressed_point_straight_ahead():
    # range 200 * 0.01 = 2 m, azimuth/elevation 0, doppler -10 * 0.01, snr 50 * 0.1
    (p,) = parse_compressed_points(encode_compressed_points([(0, 0, -10, 200, 50)]))
    assert p.x == pytest.approx(0) and p.z == pytest.approx(0)
    assert p.y == pytest.approx(2.0)
    assert p.velocity == pytest.approx(-0.1)
    assert p.snr == pytest.approx(5.0)


def test_compressed_point_angles_follow_ti_conversion():
    az, el, r = 0.5, -0.25, 1.0  # radians, metres
    payload = encode_compressed_points([(-25, 50, 0, 100, 0)], units=(0.01, 0.01, 1, 0.01, 1))
    (p,) = parse_compressed_points(payload)
    assert p.x == pytest.approx(r * math.sin(az) * math.cos(el), abs=1e-6)
    assert p.y == pytest.approx(r * math.cos(az) * math.cos(el), abs=1e-6)
    assert p.z == pytest.approx(r * math.sin(el), abs=1e-6)


def test_compressed_points_empty_payload_and_unit_only():
    assert parse_compressed_points(b"") == []
    assert parse_compressed_points(encode_compressed_points([])) == []


@pytest.mark.parametrize("cut", [1, 7, 21])
def test_compressed_points_bad_length(cut):
    payload = encode_compressed_points([(0, 0, 0, 100, 0)] * 3)
    with pytest.raises(CorruptFrameError):
        parse_compressed_points(payload[:-cut] if cut < 21 else payload[:19])


def test_frame_points_include_compressed_points():
    raw = build_lab_frame(1, compressed_points=encode_compressed_points([(0, 0, 0, 100, 0)] * 2))
    frame = parse_frame(raw)
    assert len(frame.points) == 2
    assert all(isinstance(p, DetectedPoint) for p in frame.points)


# --- total_packet_len fallback ---------------------------------------------------


def short_total_frame(n: int, pad: bool = False) -> bytes:
    """A frame whose total_packet_len stops before its last TLV ends."""
    return build_lab_frame(
        n, targets=[make_target()], vitals=[make_vitals()], total_len=64, pad=pad
    )


def test_parse_frame_strict_raises_length_mismatch():
    with pytest.raises(LengthMismatchError):
        parse_frame(short_total_frame(1))


def test_parse_frame_lenient_walks_tlvs():
    raw = short_total_frame(1)
    frame = parse_frame(raw, trust_total_len=False)
    assert frame.length_mismatch
    assert frame.length == len(raw)
    assert [t.type for t in frame.tlvs] == [TLV_TARGET_LIST, TLV_VITAL_SIGNS]


def test_stream_recovers_frames_with_short_total_len():
    data = short_total_frame(1) + short_total_frame(2) + build_lab_frame(3, presence=True)
    stream = FrameStream()
    out = []
    for chunk in chunked(data, [5, 64, 1]):
        out += stream.feed(chunk)
    assert [f.header.frame_number for f in out] == [1, 2, 3]
    assert stream.length_mismatches == 2
    assert stream.corrupt_frames == 0
    assert stream.dropped_bytes == 0


def test_stream_fallback_skips_padding_as_dropped_bytes():
    # Whether the lab pads after a short total_packet_len is unknown; if it
    # does, the padding is skipped by resyncing on the next magic word.
    padded = short_total_frame(1, pad=True)
    padding = len(padded) - len(short_total_frame(1))
    stream = FrameStream()
    out = stream.feed(padded + build_lab_frame(2, presence=True))
    assert [f.header.frame_number for f in out] == [1, 2]
    assert stream.dropped_bytes == padding > 0


def test_fallback_never_swallows_the_next_frame():
    good1 = build_lab_frame(1, presence=True)
    bad = bytearray(build_lab_frame(2, presence=True))
    struct.pack_into("<I", bad, 40 + 4, 500)  # presence TLV claims 500 bytes
    good3 = build_lab_frame(3, presence=False) + bytes(600)  # enough bytes to reach 500
    stream = FrameStream()
    out = stream.feed(good1 + bytes(bad) + good3)
    assert [f.header.frame_number for f in out] == [1, 3]
    assert stream.corrupt_frames == 1
    assert stream.length_mismatches == 0


def test_oob_frames_unaffected_by_fallback():
    data = b"".join(build_frame(i, [DetectedPoint(1, 2, 0, 0)]) for i in range(5))
    stream = FrameStream()
    assert len(stream.feed(data)) == 5
    assert stream.length_mismatches == 0


# --- lab TLV decoders --------------------------------------------------------------


def test_decode_lab_round_trip():
    target = make_target(tid=2, x=0.5, y=2.0, z=1.0, vx=0.25, confidence=0.75)
    vitals = make_vitals(target_id=2)
    raw = build_lab_frame(
        7,
        targets=[target],
        target_index=bytes([2, 255, 253]),
        heights=[TargetHeight(2, 1.5, 0.5)],
        presence=True,
        vitals=[vitals],
    )
    frame = parse_frame(raw)
    assert is_lab_frame(frame)
    out = decode_lab(frame)
    assert out.frame_number == 7
    assert out.targets == [target]
    assert out.targets[0].speed == pytest.approx(0.25)
    assert out.target_index == bytes([2, 255, 253])
    assert out.heights == [TargetHeight(2, 1.5, 0.5)]
    assert out.presence is True
    assert out.vitals == [vitals]


def test_decode_lab_missing_tlvs():
    out = decode_lab(parse_frame(build_lab_frame(1)))
    assert out == LabOutput(frame_number=1)
    assert not is_lab_frame(parse_frame(build_lab_frame(1)))


def test_oob_frame_is_not_lab():
    assert not is_lab_frame(parse_frame(build_frame(1, [DetectedPoint(1, 2, 0, 0)])))


def test_lab_decoders_reject_bad_lengths():
    with pytest.raises(CorruptFrameError):
        parse_targets(bytes(111))
    with pytest.raises(CorruptFrameError):
        parse_presence(bytes(3))
    with pytest.raises(CorruptFrameError):
        parse_vital_signs(bytes(135))


def test_presence_zero_is_false():
    assert parse_presence(bytes(4)) is False


def test_corrupt_lab_tlv_reported_by_inspect_not_fatal():
    bad = build_frame(1, (), [Tlv(TLV_PRESENCE, bytes(3))])
    good = build_lab_frame(2, presence=True)
    report = inspect_capture(bad + good)
    assert report.frames == 2
    assert [o.frame_number for o in report.lab] == [2]
    assert len(report.lab_decode_errors) == 1
    assert any("lab TLVs that failed to decode: 1" in line for line in report.lines())


# --- vital-signs smoothing ----------------------------------------------------------


def lab_out(n, *vitals, targets=True):
    return LabOutput(n, targets=[make_target()] if targets else [], vitals=list(vitals))


def test_smoother_statuses():
    s = VitalsSmoother()
    (r,) = s.update(lab_out(1, make_vitals(breathing_deviation=0)))
    assert r.status == STATUS_NO_PERSON and r.heart_rate is None
    (r,) = s.update(lab_out(2, make_vitals(), targets=False))
    assert r.status == STATUS_NO_PERSON
    (r,) = s.update(lab_out(3, make_vitals(breathing_deviation=0.01)))
    assert r.status == STATUS_LOW_BREATHING and r.breathing_rate is None
    (r,) = s.update(lab_out(4, make_vitals(breathing_rate=0)))
    assert r.status == STATUS_UPDATING and r.breathing_rate is None
    (r,) = s.update(lab_out(5, make_vitals()))
    assert r.status == STATUS_BREATHING and r.breathing_rate == 15.0


def test_smoother_updating_while_heart_median_zero():
    s = VitalsSmoother()
    (r,) = s.update(lab_out(1, make_vitals(heart_rate=0)))
    assert r.status == STATUS_UPDATING and r.heart_rate is None


def test_smoother_heart_rate_is_median_of_last_ten_per_target():
    s = VitalsSmoother()
    for i, hr in enumerate([10, 20, 30] + [100] * 10):
        (r,) = s.update(lab_out(i, make_vitals(heart_rate=hr)))
    assert r.heart_rate == 100  # the three early values have rolled out
    (other,) = s.update(lab_out(99, make_vitals(target_id=1, heart_rate=50)))
    assert other.heart_rate == 50  # separate history per target


# --- text output ------------------------------------------------------------------------


def test_summary_has_counts_only():
    outputs = [
        LabOutput(1, targets=[make_target()], presence=True, vitals=[make_vitals(heart_rate=72)]),
        LabOutput(2, presence=False),
    ]
    text = "\n".join(lab_summary_lines(outputs))
    assert "frames with targets: 1/2" in text
    assert "presence flag: yes 1, no 1" in text
    assert "vital-signs packets: 1 (breathing: 1)" in text
    assert "72" not in text  # no vital-sign values


def test_vitals_lines():
    lines = vitals_lines(vitals_readings([lab_out(4, make_vitals(heart_rate=60))]))
    assert "heart/min" in lines[1]
    assert "60.0" in lines[2] and "breathing" in lines[2]
    assert vitals_lines([]) == ["vital signs: none in this capture"]


def test_targets_lines():
    lines = targets_lines([LabOutput(3, targets=[make_target(tid=4)], presence=True)])
    assert "frame 3: 1 targets, presence yes" in lines
    assert any(line.split()[0] == "4" for line in lines[3:])


# --- capture integration ------------------------------------------------------------


def test_capture_counts_lab_frames_and_mismatches():
    data = short_total_frame(1) + build_lab_frame(
        2, compressed_points=encode_compressed_points([(0, 0, 0, 100, 0)] * 3)
    )
    lines = []
    stats = run_capture(FakeDataPort([data]), max_frames=2, clock=FakeClock(), out=lines.append)
    assert stats.frames == 2
    assert stats.points == 3
    assert stats.lab_frames == 2
    assert stats.vitals_packets == 1
    assert stats.length_mismatches == 1
    assert stats.missing_points_tlv == 0
    assert "length mismatches: 1" in lines[-1] and "vital-signs packets: 1" in lines[-1]


def test_summary_status_timeline_has_no_values():
    from radar_activity.tracking import status_runs

    outputs = [
        lab_out(16, make_vitals(heart_rate=72)),
        lab_out(32, make_vitals(heart_rate=72)),
        lab_out(48, make_vitals(heart_rate=72, breathing_deviation=0.01)),
        lab_out(64, make_vitals(heart_rate=72)),
    ]
    readings = vitals_readings(outputs)
    assert status_runs(readings) == [
        (16, STATUS_BREATHING, 2, [24, 24]),
        (48, STATUS_LOW_BREATHING, 1, [24]),
        (64, STATUS_BREATHING, 1, [24]),
    ]
    text = "\n".join(lab_summary_lines(outputs))
    assert "    16: breathing x2 [24]" in text and "    48: low breathing motion x1 [24]" in text
    assert "range bins (bin: packets): 24: 4" in text
    assert "72" not in text and "15.0" not in text


def test_summary_range_bin_spans():
    outputs = [
        lab_out(16, make_vitals(range_bin=23)),
        lab_out(32, make_vitals(range_bin=26)),
        lab_out(48, make_vitals(range_bin=24, breathing_deviation=0.01)),
    ]
    text = "\n".join(lab_summary_lines(outputs))
    assert "range bins (bin: packets): 23: 1, 24: 1, 26: 1" in text
    assert "    16: breathing x2 [23-26]" in text
    assert "    48: low breathing motion x1 [24]" in text


def test_vitals_lines_show_range_bin():
    (line,) = vitals_lines(vitals_readings([lab_out(4, make_vitals(range_bin=31))]))[2:]
    assert line.split()[2] == "31"
