import struct

from fakes import FakeClock, FakeDataPort, chunked

from radar_activity.capture import (
    check_frame,
    inspect_frames,
    run_capture,
    run_inspect,
    split_frames,
)
from radar_activity.fake_radar import FakeRadar, build_frame
from radar_activity.tlv_parser import DetectedPoint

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
