"""Hourly activity totals for pipeline-monitor: counts per hour, never radar values.

Frames are synthetic (fake_radar), with dummy round numbers; the point is what reaches
the summary file and what never does.
"""

import importlib
import json
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeClock, FakeDataPort
from test_recorder import CFG, HEART, T0, FakeNow, Ports

from radar_activity.cli import build_parser
from radar_activity.fake_radar import build_frame, build_lab_frame, make_target, make_vitals
from radar_activity.recorder import Recorder, RecorderSettings
from radar_activity.summary import KEEP_DAYS, PEOPLE, PRESENCE, HourActivity, SummaryFile
from radar_activity.tlv_parser import TLV_PRESENCE, FrameStream, Tlv

MONITOR_SRC = Path(__file__).parents[2] / "pipeline-monitor/src"
X, Y, Z = 1.25, 3.5, 0.75  # planted dummy position


def frames(*raw: bytes):
    return FrameStream().feed(b"".join(raw))


def lab(i, *, presence=None, people=0):
    targets = [make_target(t, x=X, y=Y, z=Z) for t in range(people)]
    return build_lab_frame(
        i, presence=presence, targets=targets, vitals=[make_vitals(heart_rate=HEART)]
    )


def test_hour_activity_counts():
    a = HourActivity()
    a.observe(frames(lab(1, presence=True, people=2), lab(2, presence=False, people=1)))
    a.observe(frames(lab(3, presence=True, people=0), lab(4, people=1)))  # 4: no presence TLV
    assert (a.lab_frames, a.presence_known, a.presence_on, a.targets) == (4, 3, 2, 4)
    assert a.values() == {PRESENCE: 66.7, PEOPLE: 1.0}


def test_non_lab_and_corrupt_frames():
    a = HourActivity()
    corrupt = build_frame(2, (), [Tlv(TLV_PRESENCE, b"\x01")])  # presence must be 4 bytes
    a.observe(frames(build_frame(1, (), []), corrupt))
    assert a.lab_frames == 0 and a.skipped == 1
    assert a.values() == {}


def test_people_without_presence_flags():
    a = HourActivity()
    a.observe(frames(lab(1, people=3)))
    assert a.values() == {PEOPLE: 3.0}


# --- the file --------------------------------------------------------------------------


def activity(presence=True, people=1, n=4):
    a = HourActivity()
    a.observe(frames(*(lab(i, presence=presence, people=people) for i in range(1, n + 1))))
    return a


def read(directory):
    return json.loads((directory / "summary.json").read_text())


def test_file_shape_and_mode(tmp_path):
    f = SummaryFile(tmp_path, now=lambda: T0 + timedelta(hours=2))
    f.add_hour(T0 + timedelta(minutes=37), activity())
    doc = read(tmp_path)
    assert set(doc) == {"schema_version", "pipeline", "updated_at", "series"}
    assert doc["pipeline"] == "radar"
    by = {s["name"]: s for s in doc["series"]}
    assert by[PRESENCE]["grain"] == "hour" and by[PRESENCE]["unit"] == "percent"
    assert by[PEOPLE]["unit"] == "count"
    assert by[PRESENCE]["points"] == [["2026-12-08T14:00:00+00:00", None, 100.0]]
    assert by[PEOPLE]["points"] == [["2026-12-08T14:00:00+00:00", None, 1.0]]
    assert (tmp_path / "summary.json").stat().st_mode & 0o777 == 0o640
    assert not (tmp_path / "summary.json.tmp").exists()


def test_same_hour_is_replaced_and_restarts_keep_hours(tmp_path):
    clock = {"now": T0}
    f = SummaryFile(tmp_path, now=lambda: clock["now"])
    f.add_hour(T0, activity(presence=True))
    f.add_hour(T0 + timedelta(hours=1), activity(presence=False))
    f.add_hour(T0 + timedelta(minutes=50), activity(presence=False))  # a restart mid-hour
    again = SummaryFile(tmp_path, now=lambda: clock["now"])
    points = {s["name"]: s["points"] for s in again.document()["series"]}[PRESENCE]
    assert [p[2] for p in points] == [0.0, 0.0] and len(points) == 2


def test_old_hours_are_dropped(tmp_path):
    clock = {"now": T0}
    f = SummaryFile(tmp_path, now=lambda: clock["now"])
    f.add_hour(T0, activity())
    clock["now"] = T0 + timedelta(days=KEEP_DAYS, hours=2)
    f.add_hour(clock["now"], activity())
    points = {s["name"]: s["points"] for s in read(tmp_path)["series"]}[PEOPLE]
    assert len(points) == 1 and points[0][0].startswith("2027-01-07")


def test_empty_hour_writes_nothing(tmp_path):
    SummaryFile(tmp_path).add_hour(T0, HourActivity())
    assert not (tmp_path / "summary.json").exists()


def test_no_folder_no_file(tmp_path):
    f = SummaryFile(None)
    f.add_hour(T0, activity())
    assert list(tmp_path.iterdir()) == []


def test_bad_previous_file_is_ignored(tmp_path, caplog):
    (tmp_path / "summary.json").write_text("{not json")
    with caplog.at_level(logging.WARNING):
        f = SummaryFile(tmp_path, now=lambda: T0)
    assert "JSONDecodeError" in caplog.text
    f.add_hour(T0, activity())
    assert read(tmp_path)["series"][0]["points"]


def test_write_failure_is_logged_not_raised(tmp_path, caplog):
    missing = tmp_path / "gone"
    with caplog.at_level(logging.WARNING):
        SummaryFile(missing).add_hour(T0, activity())
    assert "couldn't write the pipeline-monitor summary file (FileNotFoundError)" in caplog.text


# --- with the recorder -----------------------------------------------------------------


@pytest.fixture
def recorder(tmp_path):
    cfg = tmp_path / "radar.cfg"
    cfg.write_text(CFG)
    out = tmp_path / "summary"
    out.mkdir()

    def make(chunks, **kw):
        clock = FakeClock(0.01)
        settings = RecorderSettings(
            cfg_path=cfg,
            out_dir=tmp_path / "raw",
            summary_dir=out,
            cli_port="cli",
            data_port="data",
            probe_seconds=0.05,
            silence_seconds=1.0,
            **kw,
        )
        return Recorder(
            settings, Ports(FakeDataPort(chunks)), clock=clock, now=FakeNow(clock, 6000)
        )

    return make, out


def test_recorder_writes_one_point_per_hour(recorder):
    make, out = recorder
    chunks = [lab(i, presence=i % 2 == 0, people=2) for i in range(1, 401)]
    rec = make(chunks, duration=2.5)
    rec.run()
    doc = read(out)
    by = {s["name"]: s["points"] for s in doc["series"]}
    assert len(by[PRESENCE]) == rec.hours_completed + 1 >= 3
    times = [p[0] for p in by[PRESENCE]]
    assert times == sorted(times) and times[0] == "2026-12-08T14:00:00+00:00"
    assert all(40 <= p[2] <= 60 for p in by[PRESENCE])
    assert all(p[2] == 2.0 for p in by[PEOPLE])


def test_summary_never_contains_radar_values(recorder):
    make, out = recorder
    rec = make([lab(i, presence=True, people=1) for i in range(1, 6)], duration=0.3)
    rec.run()
    text = (out / "summary.json").read_text()
    for planted in (str(HEART), "72", str(X), str(Y), str(Z), "breath", "heart"):
        assert planted not in text


def test_cli_option():
    parser = build_parser()
    base = ["record", "--cfg", "c", "--dir", "d"]
    assert parser.parse_args([*base, "--summary-dir", "/x"]).summary_dir == Path("/x")
    assert parser.parse_args([*base, "--summary-dir", ""]).summary_dir is None  # unset setting
    assert parser.parse_args(base).summary_dir is None


@pytest.mark.skipif(not MONITOR_SRC.exists(), reason="pipeline-monitor isn't next to this repo")
def test_pipeline_monitor_accepts_it(tmp_path):
    """Run the real validator from the pipeline-monitor repo next door."""
    f = SummaryFile(tmp_path, now=lambda: T0 + timedelta(hours=1))
    f.add_hour(T0, activity())
    f.add_hour(T0 + timedelta(hours=1), activity(presence=False, people=0))
    sys.path.insert(0, str(MONITOR_SRC))
    try:
        module = importlib.import_module("pipeline_monitor.summary")
        parsed = module.parse_summary(read(tmp_path), expected_name="radar")
    finally:
        sys.path.remove(str(MONITOR_SRC))
        for name in [n for n in sys.modules if n.split(".")[0] == "pipeline_monitor"]:
            del sys.modules[name]
    assert [len(s.points) for s in parsed.series] == [2, 2]
    assert parsed.series[0].points[0].t == datetime(2026, 12, 8, 14, tzinfo=UTC)


def test_values_rounding_is_stable():
    a = HourActivity(lab_frames=3, presence_known=3, presence_on=1, targets=1)
    assert a.values() == {PRESENCE: 33.3, PEOPLE: 0.33}
