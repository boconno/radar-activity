"""The data platform side: hourly counts landed by the recorder, the backfill from capture
files, the dbt build and the Parquet export. Synthetic frames and tmp folders only; the
planted vital sign and position must never reach a landing file, a status file or a log."""

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_recorder import HEART, T0, lab_frames
from test_summary import X, lab

from radar_activity.cli import main
from radar_activity.landing import FIELDS, append_hour, backfill, hour_row, landed_hours
from radar_activity.summary import HourActivity
from radar_activity.tlv_parser import FrameStream
from radar_activity.transform import (
    DbtBuildFailed,
    ExportError,
    TransformSettings,
    dbt_summary,
    exportable_columns,
    run,
)

MONITOR_SRC = Path(__file__).parents[2] / "pipeline-monitor/src"
INSIGHTS_CONTRACT = Path(__file__).parents[2] / "insights/contracts/radar/fct_hourly_activity.json"


def activity(*raw: bytes) -> HourActivity:
    a = HourActivity()
    a.observe(FrameStream().feed(b"".join(raw)))
    return a


# --- landing ---------------------------------------------------------------------------


def test_hour_row_is_counts_only():
    a = activity(lab(1, presence=True, people=2), lab(2, presence=False, people=1))
    row = hour_row(datetime(2026, 12, 8, 14, 37, 5, tzinfo=UTC), 3, a)
    assert row == {
        "hour_start": "2026-12-08T14:00:00Z",
        "frames": 3,
        "lab_frames": 2,
        "presence_frames": 2,
        "present_frames": 1,
        "target_frames": 3,
        "skipped_frames": 0,
    }
    assert set(row) == {"hour_start", *FIELDS}


def test_append_hour_is_owner_only_and_monthly(tmp_path):
    a = activity(lab(1, presence=True, people=1))
    append_hour(tmp_path, datetime(2026, 11, 30, 23, tzinfo=UTC), 1, a)
    append_hour(tmp_path, datetime(2026, 12, 1, 0, tzinfo=UTC), 1, a)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["hours-2026-11.jsonl", "hours-2026-12.jsonl"]
    assert stat.S_IMODE((tmp_path / files[0]).stat().st_mode) == 0o600
    assert landed_hours(tmp_path) == {"2026-11-30T23:00:00Z", "2026-12-01T00:00:00Z"}


def test_append_failure_is_logged_not_raised(tmp_path, caplog):
    append_hour(tmp_path / "missing", T0, 1, HourActivity())
    assert "couldn't write the hour's activity counts (FileNotFoundError)" in caplog.text
    append_hour(None, T0, 1, HourActivity())  # no folder set: nothing to do


def test_recorder_lands_each_closed_hour(tmp_path):
    from fakes import FakeClock, FakeDataPort
    from test_recorder import FakeNow, Ports

    from radar_activity.recorder import Recorder, RecorderSettings

    cfg = tmp_path / "radar.cfg"
    cfg.write_text("sensorStop\nsensorStart\n")
    landing = tmp_path / "landing"
    settings = RecorderSettings(
        cfg_path=cfg,
        out_dir=tmp_path / "raw",
        landing_dir=landing,
        cli_port="cli",
        data_port="data",
        probe_seconds=0.05,
        silence_seconds=1.0,
        duration=2.5,
    )
    clock = FakeClock(0.01)
    Recorder(
        settings, Ports(FakeDataPort(lab_frames(400))), clock=clock, now=FakeNow(clock, 6000)
    ).run()
    assert stat.S_IMODE(landing.stat().st_mode) == 0o700
    rows = [json.loads(line) for line in (landing / "hours-2026-12.jsonl").read_text().splitlines()]
    assert len(rows) >= 3 and rows[0]["hour_start"] == "2026-12-08T14:00:00Z"
    assert all(r["frames"] > 0 and r["present_frames"] == r["lab_frames"] for r in rows)
    text = "".join(p.read_text() for p in landing.iterdir())
    assert str(HEART) not in text and str(X) not in text


# --- backfill --------------------------------------------------------------------------


def test_backfill_lands_past_hours_once(tmp_path):
    raw, landing = tmp_path / "raw", tmp_path / "landing"
    raw.mkdir()
    (raw / "capture-20261208T12Z.bin").write_bytes(b"".join(lab_frames(5)))
    (raw / "capture-20261208T13Z.bin").write_bytes(b"".join(lab_frames(3)))
    (raw / "capture-20261208T14Z.bin").write_bytes(b"".join(lab_frames(2)))  # current hour
    (raw / "notes.txt").write_text("not a capture")
    now = datetime(2026, 12, 8, 14, 30, tzinfo=UTC)
    assert backfill(raw, landing, now) == (2, 1)
    rows = [json.loads(line) for line in (landing / "hours-2026-12.jsonl").read_text().splitlines()]
    assert [(r["hour_start"], r["frames"]) for r in rows] == [
        ("2026-12-08T12:00:00Z", 5),
        ("2026-12-08T13:00:00Z", 3),
    ]
    assert backfill(raw, landing, now + timedelta(hours=1)) == (1, 2)  # only 14Z is new
    assert str(HEART) not in (landing / "hours-2026-12.jsonl").read_text()


def test_backfill_command(tmp_path, capsys):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "capture-20200101T00Z.bin").write_bytes(b"".join(lab_frames(2)))
    rc = main(["backfill", "--raw-dir", str(raw), "--landing-dir", str(tmp_path / "landing")])
    assert rc == 0 and "landed 1 hours" in capsys.readouterr().out
    assert main(["backfill", "--raw-dir", str(tmp_path / "nope"), "--landing-dir", "x"]) == 2


# --- the transform ---------------------------------------------------------------------


def land(directory: Path, hours: int, start: datetime) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for h in range(hours):
        t = start + timedelta(hours=h)
        a = HourActivity(lab_frames=100, presence_known=90, presence_on=h % 90, targets=150)
        append_hour(directory, t, 120, a)


@pytest.fixture
def platform(tmp_path):
    export = tmp_path / "export"
    status = tmp_path / "status"
    export.mkdir()
    status.mkdir()
    settings = TransformSettings(
        landing_dir=tmp_path / "landing",
        database=tmp_path / "work" / "radar.duckdb",
        work_dir=tmp_path / "work",
        export_dir=export,
        status_dir=status,
    )
    return settings, lambda: json.loads((status / "status.json").read_text())


def test_transform_builds_and_exports(platform):
    import duckdb

    settings, status = platform
    land(settings.landing_dir, 48, datetime(2026, 11, 1, 0, tzinfo=UTC))  # across DST's end
    # A restart closed one hour twice: two partial rows for the same hour.
    append_hour(settings.landing_dir, datetime(2026, 11, 1, 3, 40, tzinfo=UTC), 7, HourActivity())
    assert run(settings) == 0
    path = settings.export_dir / "fct_hourly_activity.parquet"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert not list(settings.export_dir.glob("*.tmp"))
    rows = duckdb.sql(f"select * from '{path}' order by hour_start_utc").fetchall()
    assert len(rows) == 48
    cols = [c[0] for c in duckdb.sql(f"describe select * from '{path}'").fetchall()]
    assert cols[:4] == ["hour_start_utc", "hour_start_local", "activity_date", "local_hour"]
    by_utc = {r[0]: r for r in rows}
    assert by_utc[datetime(2026, 11, 1, 3)][4] == 127  # 120 + 7, summed
    # 05:00 and 06:00 UTC are both 1 AM local on the night the clocks go back.
    assert by_utc[datetime(2026, 11, 1, 5)][3] == by_utc[datetime(2026, 11, 1, 6)][3] == 1
    run_ = status()["runs"][0]
    assert run_["status"] == "success" and run_["rows_synced"] == 48
    assert run_["dbt"]["error"] == 0 and run_["dbt"]["pass"] >= 5


def test_transform_without_an_export_folder_still_builds(platform):
    settings, status = platform
    os.rmdir(settings.export_dir)
    land(settings.landing_dir, 3, datetime(2026, 11, 5, tzinfo=UTC))
    assert run(settings) == 0
    assert status()["runs"][0]["status"] == "success"


def test_transform_with_nothing_landed_fails_by_name(platform, caplog):
    settings, status = platform
    assert run(settings) == 1
    r = status()["runs"][0]
    assert (r["failed_step"], r["error_type"]) == ("landing", "NoLandingData")


def test_failed_dbt_test_is_reported_by_name(platform):
    settings, status = platform
    settings.landing_dir.mkdir()
    bad = {
        "hour_start": "2026-11-05T00:00:00Z",
        "frames": 1,
        "lab_frames": 5,
        "presence_frames": 5,
        "present_frames": 1,
        "target_frames": 0,
        "skipped_frames": 0,
    }
    (settings.landing_dir / "hours-2026-11.jsonl").write_text(json.dumps(bad) + "\n")
    assert run(settings) == 1
    r = status()["runs"][0]
    assert (r["failed_step"], r["error_type"]) == ("dbt_build", DbtBuildFailed.__name__)
    assert r["dbt"]["failed_tests"] == ["assert_hourly_counts_are_consistent"]
    assert not (settings.export_dir / "fct_hourly_activity.parquet").exists()


def test_pipeline_monitor_accepts_the_status(platform, monkeypatch):
    if not MONITOR_SRC.exists():
        pytest.skip("pipeline-monitor isn't next to this repo")
    monkeypatch.syspath_prepend(str(MONITOR_SRC))
    from pipeline_monitor.contract import parse_status

    settings, status = platform
    land(settings.landing_dir, 2, datetime(2026, 11, 5, tzinfo=UTC))
    run(settings)
    parsed = parse_status(status(), expected_name="radar-transform")
    assert parsed.runs[0].status == "success"


def test_export_refuses_untagged_or_uncontracted_columns():
    model = {
        "resource_type": "model",
        "name": "m",
        "config": {"contract": {"enforced": True}},
        "columns": {"a": {"meta": {"sensitivity": "internal"}}, "b": {"meta": {}}},
    }
    with pytest.raises(ExportError, match=r"m\.b has no sensitivity tier"):
        exportable_columns({"nodes": {"x": model}}, "m")
    model["columns"]["b"]["meta"]["sensitivity"] = "restricted"
    assert exportable_columns({"nodes": {"x": model}}, "m") == ["a"]
    model["config"]["contract"]["enforced"] = False
    with pytest.raises(ExportError, match="no enforced contract"):
        exportable_columns({"nodes": {"x": model}}, "m")


def test_dbt_summary_counts_tests_only(tmp_path):
    results = tmp_path / "run_results.json"
    results.write_text(
        json.dumps(
            {
                "results": [
                    {"unique_id": "model.radar.fct_hourly_activity", "status": "success"},
                    {"unique_id": "test.radar.unique_x.abc", "status": "pass"},
                    {"unique_id": "test.radar.counts_ok", "status": "fail"},
                    {"unique_id": "test.radar.maybe.def", "status": "warn"},
                ]
            }
        )
    )
    assert dbt_summary(results) == {
        "pass": 1,
        "warn": 1,
        "error": 1,
        "skip": 0,
        "failed_tests": ["counts_ok", "maybe"],
    }


def test_insights_contract_matches_the_mart():
    """insights keeps a copy of this mart's contract; a change here must change it there."""
    if not INSIGHTS_CONTRACT.exists():
        pytest.skip("insights isn't next to this repo, or its radar contract isn't written yet")
    import yaml

    contract = json.loads(INSIGHTS_CONTRACT.read_text())
    doc = yaml.safe_load(
        (Path(__file__).parents[1] / "transform/models/marts/_marts__models.yml").read_text()
    )
    (model,) = doc["models"]
    ours = [
        {"name": c["name"], "type": c["data_type"], "sensitivity": c["meta"]["sensitivity"]}
        for c in model["columns"]
    ]
    theirs = [
        {"name": c["name"], "type": c["type"], "sensitivity": c["sensitivity"]}
        for c in contract["columns"]
    ]
    assert ours == theirs
    assert contract["grain"] == model["meta"]["grain"]
