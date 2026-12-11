"""The always-on recorder and its pipeline-monitor status file. Fake ports and clocks only.

Config commands are dummies with round numbers (see test_duty_cycle.py), and vital-sign
values are dummies too: the point is that they never reach the status file or the logs.
"""

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeCliPort, FakeClock, FakeDataPort

from radar_activity.cli import main
from radar_activity.cli_config import CommandFailed, CommandTimeout
from radar_activity.fake_radar import build_lab_frame, make_vitals
from radar_activity.recorder import (
    EXIT_NEEDS_POWER_CYCLE,
    ConfigRefused,
    NoRadarData,
    PortNotFound,
    Recorder,
    RecorderSettings,
    find_ports,
    prune,
)
from radar_activity.status import MAX_RUNS, StatusFile

PROFILE = "profileCfg 0 0 10 0 40 " + " ".join(["0"] * 9)
CFG = f"sensorStop\n{PROFILE}\nchirpCfg 0 1 0 0 0 0 0 1\nframeCfg 0 1 16 0 100 1 0\nsensorStart\n"
HIGH = f"{PROFILE}\nchirpCfg 0 1 0 0 0 0 0 1\nframeCfg 0 1 16 0 1 1 0\n"  # 160 %
T0 = datetime(2026, 12, 8, 14, 0, 0, tzinfo=UTC)
HEART = 72.5  # planted dummy value


def lab_frames(n: int, start: int = 1) -> list[bytes]:
    return [
        build_lab_frame(i, presence=True, vitals=[make_vitals(heart_rate=HEART)])
        for i in range(start, start + n)
    ]


class FakeNow:
    """Wall clock driven by the fake monotonic clock: ``scale`` wall seconds per tick."""

    def __init__(self, clock: FakeClock, scale: float = 1.0, start: datetime = T0):
        self.clock, self.scale, self.start = clock, scale, start

    def __call__(self) -> datetime:
        return self.start + timedelta(seconds=self.clock.now * self.scale)


class Ports:
    def __init__(self, data: FakeDataPort, cli: FakeCliPort | None = None):
        self.ports = {"cli": cli or FakeCliPort(), "data": data}
        self.opened: list[tuple[str, int]] = []

    def __call__(self, name: str, baud: int):
        self.opened.append((name, baud))
        return self.ports[name]


@pytest.fixture
def setup(tmp_path):
    cfg = tmp_path / "radar.cfg"
    cfg.write_text(CFG)
    status_dir = tmp_path / "status"
    status_dir.mkdir()

    def make(chunks, *, cfg_text=None, scale=1.0, **kw):
        if cfg_text is not None:
            cfg.write_text(cfg_text)
        clock = FakeClock(0.01)
        settings = RecorderSettings(
            cfg_path=cfg,
            out_dir=tmp_path / "raw",
            status_dir=status_dir,
            cli_port="cli",
            data_port="data",
            probe_seconds=0.05,
            silence_seconds=1.0,
            **kw,
        )
        ports = Ports(FakeDataPort(chunks))
        rec = Recorder(settings, ports, clock=clock, now=FakeNow(clock, scale))
        return rec, ports

    def status():
        return json.loads((status_dir / "status.json").read_text())

    return make, status, tmp_path / "raw"


def test_already_streaming_records_without_sending_config(setup):
    make, status, raw = setup
    frames = lab_frames(5)
    rec, ports = make(frames, duration=0.5)
    rec.run()
    assert [name for name, _ in ports.opened] == ["data"]  # CLI port never opened
    assert rec.configs_sent == 0
    (f,) = raw.iterdir()
    assert f.name == "capture-20261208T14Z.bin"
    assert f.read_bytes() == b"".join(frames)
    (run,) = status()["runs"]
    assert run["status"] == "success" and run["rows_synced"] == 5


def test_silent_radar_gets_configured_then_recorded(setup):
    make, status, _ = setup
    frames = lab_frames(3)
    rec, ports = make([b""] * 10 + frames, duration=0.5)
    rec.run()
    assert rec.configs_sent == 1
    assert ports.ports["cli"].written[0] == "sensorStop"
    assert ports.ports["cli"].written[-1] == "sensorStart"
    assert status()["runs"][0]["rows_synced"] == 3


def test_radar_goes_silent_resends_once_then_fails(setup):
    make, status, _ = setup
    rec, _ = make(lab_frames(2))  # then silence forever
    with pytest.raises(NoRadarData):
        rec.run()
    assert rec.configs_sent == 1
    (run,) = status()["runs"]
    assert run["status"] == "failure"
    assert run["failed_step"] == "record" and run["error_type"] == "NoRadarData"
    assert run["rows_synced"] == 2


def test_duty_cycle_refusal_never_opens_ports(setup):
    make, status, _ = setup
    rec, ports = make(lab_frames(2), cfg_text=HIGH)
    with pytest.raises(ConfigRefused):
        rec.run()
    assert ports.opened == []
    (run,) = status()["runs"]
    assert run["failed_step"] == "configure" and run["error_type"] == "ConfigRefused"


def test_missing_ports_reported(tmp_path):
    settings = RecorderSettings(tmp_path / "x.cfg", tmp_path / "raw", status_dir=tmp_path)
    rec = Recorder(settings, open_port=None, globber=lambda pattern: [])
    with pytest.raises(PortNotFound):
        rec.run()
    (run,) = json.loads((tmp_path / "status.json").read_text())["runs"]
    assert run["failed_step"] == "find_ports" and run["error_type"] == "PortNotFound"


def test_find_ports():
    def globber(pattern):
        return [pattern.replace("*CP2105*", "usb-CP2105_X")]

    cli, data = find_ports(globber)
    assert cli.endswith("-if00-port0") and data.endswith("-if01-port0")
    with pytest.raises(PortNotFound):
        find_ports(lambda pattern: [pattern, pattern])  # two radars: ambiguous


def test_hourly_files_status_runs_and_retention(setup):
    make, status, raw = setup
    raw.mkdir()
    old = raw / "capture-20261101T13Z.bin"  # > 30 days before T0
    recent = raw / "capture-20261201T13Z.bin"
    other = raw / "notes.txt"
    for p in (old, recent, other):
        p.write_bytes(b"x")
    # 1 tick = 0.01 s of fake clock = 60 wall seconds: an hour passes every ~60 ticks.
    rec, _ = make(lab_frames(400), scale=6000, duration=2.5)
    rec.run()
    hours = sorted(p.name for p in raw.glob("capture-20261208T*Z.bin"))
    assert len(hours) >= 3 and hours[0] == "capture-20261208T14Z.bin"
    assert not old.exists() and recent.exists() and other.exists()
    runs = status()["runs"]
    assert len(runs) == len(hours) == rec.hours_completed + 1
    assert all(r["status"] == "success" and r["rows_synced"] > 0 for r in runs)
    assert runs[0]["started_at"] > runs[-1]["started_at"]  # newest first


def test_prune_only_touches_old_capture_files(tmp_path):
    for name in ("capture-20261107T13Z.bin", "capture-20261108T15Z.bin", "capture-x.bin"):
        (tmp_path / name).write_bytes(b"")
    removed = prune(tmp_path, T0, retention_days=30)
    assert [p.name for p in removed] == ["capture-20261107T13Z.bin"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "capture-20261108T15Z.bin",
        "capture-x.bin",
    ]


def test_stop_closes_the_hour_as_success(setup):
    make, status, _ = setup

    class StoppingPort(FakeDataPort):
        def read(self, size=1):
            if not self._chunks:
                raise KeyboardInterrupt  # what the SIGTERM handler raises
            return super().read(size)

    rec, ports = make([])
    ports.ports["data"] = StoppingPort(lab_frames(4))
    rec.run()
    (run,) = status()["runs"]
    assert run["status"] == "success" and run["finished_at"] is not None


# --- status file ----------------------------------------------------------------------


def test_status_never_contains_radar_values(setup):
    make, status, _ = setup
    rec, _ = make(lab_frames(5), duration=0.3)
    rec.run()
    text = (rec.settings.status_dir / "status.json").read_text()
    assert str(HEART) not in text and "72" not in text
    doc = status()
    assert set(doc) == {
        "schema_version",
        "pipeline",
        "updated_at",
        "expected_interval_hours",
        "runs",
    }
    assert doc["pipeline"] == "radar" and doc["expected_interval_hours"] == 1
    for run in doc["runs"]:
        assert run["started_at"].endswith("+00:00") and run["finished_at"].endswith("+00:00")


def test_status_file_mode_and_atomic_write(tmp_path):
    old_umask = os.umask(0o077)
    try:
        StatusFile(tmp_path, now=lambda: T0).start_run(T0)
    finally:
        os.umask(old_umask)
    assert (tmp_path / "status.json").stat().st_mode & 0o777 == 0o640
    assert not (tmp_path / "status.json.tmp").exists()


def test_status_keeps_runs_across_restarts_and_closes_a_crashed_one(tmp_path):
    first = StatusFile(tmp_path, now=lambda: T0)
    first.start_run(T0)  # never finished: the process "crashed"
    second = StatusFile(tmp_path, now=lambda: T0 + timedelta(hours=1))
    assert second.runs[0]["status"] == "canceled"
    assert second.runs[0]["finished_at"] == "2026-12-08T14:00:00+00:00"
    second.start_run(T0 + timedelta(hours=1))
    assert [r["status"] for r in second.runs] == ["running", "canceled"]


def test_status_caps_runs(tmp_path):
    s = StatusFile(tmp_path, now=lambda: T0)
    for i in range(MAX_RUNS + 5):
        s.start_run(T0 + timedelta(hours=i))
        s.finish_run(T0 + timedelta(hours=i, minutes=59), "success", i)
    assert len(s.runs) == MAX_RUNS and s.runs[0]["rows_synced"] == MAX_RUNS + 4


def test_status_write_failure_is_logged_not_raised(tmp_path, caplog):
    s = StatusFile(tmp_path / "missing", now=lambda: T0)
    with caplog.at_level(logging.WARNING):
        s.start_run(T0)
    assert "couldn't write the pipeline-monitor status file (FileNotFoundError)" in caplog.text


def test_no_status_dir_writes_nothing(tmp_path):
    StatusFile(None).start_run(T0)
    assert list(tmp_path.iterdir()) == []


MONITOR_SRC = Path(__file__).resolve().parents[2] / "pipeline-monitor" / "src"


@pytest.mark.skipif(not MONITOR_SRC.exists(), reason="pipeline-monitor isn't checked out here")
def test_pipeline_monitor_accepts_the_file(setup, monkeypatch):
    monkeypatch.syspath_prepend(str(MONITOR_SRC))
    from pipeline_monitor.contract import parse_status

    make, status, _ = setup
    rec, _ = make(lab_frames(300), scale=6000, duration=1.5)
    rec.run()
    rec2, _ = make(lab_frames(2))  # then silent: a failure run
    with pytest.raises(NoRadarData):
        rec2.run()
    # rec2's fake clock starts at T0 again, like a Pi booting with a stale clock.
    parsed = parse_status(status())
    assert parsed.pipeline == "radar"
    assert parsed.runs[0].status == "failure" and parsed.runs[0].error_type == "NoRadarData"
    assert parsed.last_success is not None


# --- CLI ------------------------------------------------------------------------------


def test_record_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("signal.signal", lambda *a: None)  # don't change pytest's handlers
    cfg = tmp_path / "radar.cfg"
    cfg.write_text(CFG)
    ports = Ports(FakeDataPort(lab_frames(3)))
    rc = main(
        [
            "record",
            "--cfg",
            str(cfg),
            "--dir",
            str(tmp_path / "raw"),
            "--cli-port",
            "cli",
            "--data-port",
            "data",
            "--duration",
            "0.2",
        ],
        open_port=ports,
    )
    assert rc == 0
    assert len(list((tmp_path / "raw").glob("capture-*Z.bin"))) == 1


def test_record_command_reports_failure_by_type(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("signal.signal", lambda *a: None)
    cfg = tmp_path / "radar.cfg"
    cfg.write_text(HIGH)
    args = ["record", "--cfg", str(cfg), "--dir", str(tmp_path / "raw")]
    args += ["--cli-port", "c", "--data-port", "d"]
    with caplog.at_level(logging.ERROR):
        assert main(args, open_port=None) == 1
    assert "stopped: ConfigRefused" in caplog.text


@pytest.mark.parametrize(
    ("error", "rc"),
    [
        # Only a power-cycle helps: radar-usb-reset.service runs on exit status 3.
        (NoRadarData("silent"), EXIT_NEEDS_POWER_CYCLE),
        (CommandTimeout("sensorStart", [], "no Done"), EXIT_NEEDS_POWER_CYCLE),
        (
            CommandFailed("sensorStart", ["Error"], "radar reported an error"),
            EXIT_NEEDS_POWER_CYCLE,
        ),
        # A power-cycle wouldn't help (or the ports vanished, so it already happened).
        (ConfigRefused("duty cycle"), 1),
        (PortNotFound("no ports"), 1),
        (OSError("device disconnected"), 1),
    ],
)
def test_record_command_exit_status_asks_for_a_power_cycle(tmp_path, monkeypatch, error, rc):
    monkeypatch.setattr("signal.signal", lambda *a: None)

    def run(self):
        raise error

    monkeypatch.setattr(Recorder, "run", run)
    cfg = tmp_path / "radar.cfg"
    cfg.write_text(CFG)
    args = ["record", "--cfg", str(cfg), "--dir", str(tmp_path / "raw")]
    assert main(args, open_port=None) == rc


def test_capture_warns_when_no_data(capsys):
    rc = main(["capture", "--port", "fake", "--duration", "0.05"], lambda u, b: FakeDataPort([]))
    assert rc == 0
    assert "WARNING: no data at all from the radar" in capsys.readouterr().out


def test_status_runs_stay_newest_first_when_the_clock_goes_back(tmp_path):
    s = StatusFile(tmp_path, now=lambda: T0)
    s.start_run(T0)
    s.finish_run(T0 + timedelta(minutes=30), "success", 10)
    s.start_run(T0 - timedelta(hours=2))  # Pi booted with a stale clock
    s.finish_run(T0 - timedelta(hours=1), "success", 5)
    starts = [r["started_at"] for r in s.runs]
    assert starts == sorted(starts, reverse=True)
    assert s.runs[0]["finished_at"] >= s.runs[0]["started_at"]
