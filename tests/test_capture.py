import struct

import pytest
from fakes import FakeClock, FakeDataPort, chunked

from radar_activity.capture import (
    check_frame,
    inspect_capture,
    inspect_frames,
    point_range,
    points_lines,
    range_histogram_lines,
    run_capture,
    run_inspect,
    split_frames,
)
from radar_activity.fake_radar import FakeRadar, build_frame
from radar_activity.tlv_parser import DetectedPoint, Tlv

POINTS = [DetectedPoint(1.0, 2.0, 0.5, -0.25), DetectedPoint(-1.5, 3.0, 0.0, 1.0)]
OFF_NUM_OBJ = 28


def stream_bytes(n=20, seed=3, header_len=40):
    frames = list(FakeRadar(seed=seed, header_len=header_len).frames(n))
    return b"".join(raw for raw, _ in frames), frames


def test_capture_counts_frames_and_points():
    data, frames = stream_bytes()
    port = FakeDataPort(chunked(b"\x00garbage" + data, [7, 100, 1, 333]))
    lines = []
    stats = run_capture(port, duration=50, clock=FakeClock(0.01), out=lines.append)
    assert stats.frames == len(frames)
    assert stats.points == sum(len(p) for _, p in frames)
    assert stats.no_points_tlv == sum(1 for _, p in frames if not p)
    assert stats.missing_points_tlv == 0
    assert stats.dropped_bytes == 8
    assert stats.bytes_read == len(data) + 8
    assert any("frames/s" in line for line in lines)
    assert lines[-1].startswith("done:")


def test_capture_warns_once_on_missing_points_tlv():
    bad = bytearray(build_frame(9, []))
    struct.pack_into("<I", bad, OFF_NUM_OBJ, 3)  # header claims 3 points, no TLV
    data = bytes(bad) * 3 + build_frame(10, POINTS)
    lines = []
    stats = run_capture(FakeDataPort([data]), max_frames=4, clock=FakeClock(), out=lines.append)
    assert stats.frames == 4
    assert stats.no_points_tlv == 3
    assert stats.missing_points_tlv == 3
    warnings = [line for line in lines if line.startswith("WARNING")]
    assert len(warnings) == 1 and "frame 9" in warnings[0]


def test_capture_saves_raw_bytes(tmp_path):
    data, _ = stream_bytes(5)
    chunks = chunked(data, [50])
    path = tmp_path / "raw.bin"
    with path.open("wb") as f:
        run_capture(FakeDataPort(chunks), duration=10, save_file=f, clock=FakeClock(), out=print)
    assert path.read_bytes() == data


def test_split_frames_skips_garbage_and_incomplete_tail():
    a, b = build_frame(1, POINTS), build_frame(2, POINTS)
    buf = b"junk" + a + b"\x02\x01\x04\x03\x06\x05\x08\x07\xff\xff\xff\xff" + b + b[:20]
    assert split_frames(buf) == [a, b]
    assert split_frames(buf, max_frames=1) == [a]


def test_check_frame_good_and_bad():
    raw = build_frame(1, POINTS)
    assert check_frame(raw, 40) is None
    assert check_frame(raw, 44) is not None


def test_inspect_picks_40():
    data, _ = stream_bytes(10, header_len=40)
    report = inspect_frames(split_frames(data))
    assert report.verdict == 40
    assert report.clean[44] == 0


def test_inspect_picks_44():
    data, _ = stream_bytes(10, header_len=44)
    report = inspect_frames(split_frames(data))
    assert report.verdict == 44
    assert report.clean[40] == 0


def test_inspect_empty_frames_inconclusive():
    frames = [build_frame(i, []) for i in range(5)]
    report = inspect_frames(frames)
    assert report.informative == 0
    assert report.verdict is None
    assert "inconclusive" in report.lines()[-1]


def test_inspect_no_clean_length_inconclusive():
    bad = bytearray(build_frame(1, [], []))
    struct.pack_into("<I", bad, 32, 1)  # claim 1 TLV that isn't there
    report = inspect_frames([bytes(bad)])
    assert report.verdict is None


def test_run_inspect_reads_until_enough_frames():
    data, _ = stream_bytes(30)
    lines = []
    report = run_inspect(
        FakeDataPort(chunked(data, [64])), num_frames=5, clock=FakeClock(), out=lines.append
    )
    assert report.frames == 5
    assert "verdict: header_len=40" in lines[-1]


def test_run_inspect_timeout_with_no_data():
    report = run_inspect(FakeDataPort([]), timeout=1.0, clock=FakeClock(0.1), out=lambda s: None)
    assert report.frames == 0 and report.verdict is None


# --- inspect_capture (offline) ----------------------------------------------


def test_inspect_capture_stats():
    data, frames = stream_bytes(25)
    report = inspect_capture(b"\xffjunk" + data)
    assert report.header_test.verdict == 40
    assert report.header_len == 40 and "verdict" in report.header_len_source
    assert report.frames == 25
    assert report.points_per_frame == [len(p) for _, p in frames]
    assert report.tlv_types[1] == sum(1 for _, p in frames if p)
    assert report.no_points_tlv == sum(1 for _, p in frames if not p)
    assert report.missing_points_tlv == []
    assert report.dropped_bytes == 5
    text = "\n".join(report.lines())
    assert "TLV types seen" in text and "points per frame: min" in text


def test_inspect_capture_uses_44_verdict():
    data, frames = stream_bytes(10, header_len=44)
    report = inspect_capture(data)
    assert report.header_len == 44
    assert report.points_per_frame == [len(p) for _, p in frames]


def test_inspect_capture_reports_missing_points_tlv():
    bad = bytearray(build_frame(7, [], [Tlv(6, b"\x00" * 8)]))
    struct.pack_into("<I", bad, OFF_NUM_OBJ, 2)  # header claims 2 points, no TLV 1
    data = build_frame(6, POINTS) + bytes(bad) + build_frame(8, POINTS)
    report = inspect_capture(data)
    assert report.frames == 3
    assert report.missing_points_tlv == [7]
    assert report.tlv_types == {1: 2, 6: 1}
    assert "frame numbers: 7" in report.lines()[-1]


def test_inspect_capture_header_len_override():
    data, _ = stream_bytes(5)
    report = inspect_capture(data, header_len=44)
    assert report.header_len == 44 and report.header_len_source == "--header-len"


def test_inspect_capture_empty():
    report = inspect_capture(b"")
    assert report.frames == 0
    assert report.header_len_source.startswith("default")
    assert "no complete frames" in "\n".join(report.lines())


# --- --points listing ---------------------------------------------------------


def test_point_range():
    assert point_range(DetectedPoint(3.0, 4.0, 0.0, 0.0)) == pytest.approx(5.0)
    assert point_range(DetectedPoint(1.0, 2.0, 2.0, -1.0)) == pytest.approx(3.0)


def test_points_lines_lists_points_sorted_by_range():
    far, near = DetectedPoint(0.0, 3.0, 0.0, 0.5), DetectedPoint(0.0, 1.5, 0.0, -0.25)
    frames = inspect_capture(build_frame(4, [far, near]) + build_frame(5, [])).parsed
    lines = points_lines(frames)
    assert lines[0] == "points per frame (showing 2 of 2 frames):"
    assert lines[1] == "frame 4: 2 points"
    assert "range" in lines[2] and "velocity" in lines[2]
    assert lines[3].split() == ["0.000", "1.500", "0.000", "1.500", "-0.250"]  # nearest first
    assert lines[4].split() == ["0.000", "3.000", "0.000", "3.000", "0.500"]
    assert lines[5] == "frame 5: 0 points"


def test_points_lines_max_frames():
    data, _ = stream_bytes(8)
    lines = points_lines(inspect_capture(data).parsed, max_frames=3)
    assert lines[0] == "points per frame (showing 3 of 8 frames):"
    assert sum(1 for line in lines if line.startswith("frame ")) == 3


def test_range_histogram_bins():
    pts = [
        DetectedPoint(0.0, 1.4, 0.0, 0.0),
        DetectedPoint(0.0, 1.6, 0.0, 0.0),
        DetectedPoint(0.0, 1.7, 0.0, 0.0),
        DetectedPoint(0.0, 3.2, 0.0, 0.0),
    ]
    frames = inspect_capture(build_frame(1, pts)).parsed
    lines = range_histogram_lines(frames, bin_size=0.5)
    assert lines[0] == "range histogram (4 points from 1 frames, bin 0.5):"
    counts = {line.split(":")[0].strip(): int(line.split(":")[1].split()[0]) for line in lines[1:]}
    assert counts == {
        "1.00- 1.50": 1,
        "1.50- 2.00": 2,
        "2.00- 2.50": 0,
        "2.50- 3.00": 0,
        "3.00- 3.50": 1,
    }


def test_range_histogram_no_points():
    assert range_histogram_lines([]) == ["range histogram: no points"]
