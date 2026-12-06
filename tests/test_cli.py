"""End-to-end tests of the ``radar`` CLI with fake ports. No device is opened."""

import pytest
from fakes import FakeCliPort, FakeDataPort

from radar_activity.cli import main
from radar_activity.fake_radar import FakeRadar

# Dummy commands, not a real radar configuration (see test_duty_cycle.py).
PROFILE = "profileCfg 0 0 10 0 40 " + " ".join(["0"] * 9)
CHIRP = "chirpCfg 0 1 0 0 0 0 0 1"
LOW = f"% dummy\n\n{PROFILE}\n{CHIRP}\nframeCfg 0 1 16 0 100 1 0\n"  # 1.6 %
HIGH = f"{PROFILE}\n{CHIRP}\nframeCfg 0 1 16 0 1 1 0\n"  # 160 %


def no_port(url, baud):
    raise AssertionError("port must not be opened")


@pytest.fixture
def cfg(tmp_path):
    def write(text):
        p = tmp_path / "test.cfg"
        p.write_text(text)
        return str(p)

    return write


def test_dry_run_prints_commands_without_port(cfg, capsys):
    assert main(["send-config", cfg(LOW), "--dry-run"], open_port=no_port) == 0
    out = capsys.readouterr().out
    assert "ESTIMATED duty cycle 1.6%" in out
    assert f"would send: {PROFILE + chr(10)!r}" in out
    assert "% dummy" not in out
    assert "3 commands, no port opened" in out


def test_unknown_commands_warned_on_dry_run(cfg, capsys):
    rc = main(["send-config", cfg("sensorStop\nnotacommand 1\nflushCfg\n"), "--dry-run"], no_port)
    assert rc == 0  # a warning, not a refusal
    err = capsys.readouterr().err
    assert "warning: not a known command for either firmware: 'notacommand 1'" in err
    assert "sensorStop" not in err and "flushCfg" not in err


def test_known_commands_not_warned(cfg, capsys):
    assert main(["send-config", cfg(LOW), "--dry-run"], open_port=no_port) == 0
    assert "warning" not in capsys.readouterr().err


def test_unknown_commands_warned_before_sending(cfg, capsys):
    port = FakeCliPort()
    assert main(["send-config", cfg("dummyA\n"), "--port", "f"], lambda u, b: port) == 0
    assert "'dummyA'" in capsys.readouterr().err
    assert port.written == ["dummyA"]


def test_dry_run_terminator_escape(cfg, capsys):
    main(["send-config", cfg("dummyA\n"), "--dry-run", "--terminator", r"\r\n"], open_port=no_port)
    assert "would send: 'dummyA\\r\\n'" in capsys.readouterr().out


def test_high_duty_cycle_refused(cfg, capsys):
    assert main(["send-config", cfg(HIGH), "--dry-run"], open_port=no_port) == 2
    assert "refusing" in capsys.readouterr().err


def test_high_duty_cycle_refused_before_opening_port(cfg):
    assert main(["send-config", cfg(HIGH), "--port", "x"], open_port=no_port) == 2


def test_force_allows_high_duty_cycle(cfg, capsys):
    assert main(["send-config", cfg(HIGH), "--dry-run", "--force"], open_port=no_port) == 0
    assert "--force given" in capsys.readouterr().out


def test_port_required_without_dry_run(cfg):
    assert main(["send-config", cfg(LOW)], open_port=no_port) == 2


def test_send_config_over_fake_port(cfg, capsys):
    port = FakeCliPort()
    opened = []

    def open_port(url, baud):
        opened.append((url, baud))
        return port

    assert main(["send-config", cfg(LOW), "--port", "fake"], open_port=open_port) == 0
    assert opened == [("fake", 115200)]
    assert port.written == [PROFILE, CHIRP, "frameCfg 0 1 16 0 100 1 0"]
    assert port.closed
    assert "sent 3 commands" in capsys.readouterr().out


def test_send_config_error_exit_code(cfg, capsys):
    port = FakeCliPort(lambda line: b"Error -1\r\n")
    assert main(["send-config", cfg("dummyA\ndummyB\n"), "--port", "f"], lambda u, b: port) == 1
    assert port.written == ["dummyA"]
    assert port.closed
    assert "Error -1" in capsys.readouterr().err


def test_capture_save_and_inspect(tmp_path, capsys):
    data = b"".join(raw for raw, _ in FakeRadar(seed=5).frames(12))
    port = FakeDataPort([data])
    rc = main(
        ["capture", "--port", "fake", "--inspect", "--save", "--save-dir", str(tmp_path / "raw")],
        open_port=lambda url, baud: port,
    )
    assert rc == 0
    assert "verdict: header_len=40" in capsys.readouterr().out
    (saved,) = (tmp_path / "raw").glob("capture-*.bin")
    assert saved.read_bytes() == data
    assert port.closed


def test_capture_uses_data_baud(capsys):
    opened = []

    def open_port(url, baud):
        opened.append(baud)
        return FakeDataPort([])

    assert main(["capture", "--port", "fake", "--duration", "0.05"], open_port=open_port) == 0
    assert opened == [921600]


def test_inspect_reads_only_the_given_file(tmp_path, monkeypatch, capsys):
    import builtins
    import io
    import pathlib

    data = b"".join(raw for raw, _ in FakeRadar(seed=8).frames(15))
    capture = tmp_path / "cap.bin"
    capture.write_bytes(data)
    (tmp_path / "other.bin").write_bytes(b"must not be read")

    opened = set()
    real_open, real_path_open = io.open, pathlib.Path.open

    def tracking_open(file, *a, **kw):
        opened.add(str(file))
        return real_open(file, *a, **kw)

    def tracking_path_open(self, *a, **kw):
        opened.add(str(self))
        return real_path_open(self, *a, **kw)

    monkeypatch.setattr(io, "open", tracking_open)
    monkeypatch.setattr(builtins, "open", tracking_open)
    monkeypatch.setattr(pathlib.Path, "open", tracking_path_open)

    assert main(["inspect", str(capture)], open_port=no_port) == 0
    monkeypatch.undo()
    assert opened == {str(capture)}
    out = capsys.readouterr().out
    assert "verdict: header_len=40" in out
    assert "TLV types seen" in out
    assert "frames whose header reports points but have no points TLV: 0" in out


def test_inspect_inconclusive_exit_code(tmp_path):
    capture = tmp_path / "empty.bin"
    capture.write_bytes(b"")
    assert main(["inspect", str(capture)], open_port=no_port) == 1


def test_inspect_points_flag(tmp_path, capsys):
    data = b"".join(raw for raw, _ in FakeRadar(seed=9).frames(30))
    capture = tmp_path / "cap.bin"
    capture.write_bytes(data)
    assert main(["inspect", str(capture), "--points", "--max-frames", "2"], no_port) == 0
    out = capsys.readouterr().out
    assert "range histogram (" in out
    assert "points per frame (showing 2 of 30 frames):" in out


def test_inspect_without_points_flag_lists_no_points(tmp_path, capsys):
    capture = tmp_path / "cap.bin"
    capture.write_bytes(b"".join(raw for raw, _ in FakeRadar(seed=9).frames(5)))
    main(["inspect", str(capture)], open_port=no_port)
    assert "points per frame (" not in capsys.readouterr().out


def lab_capture(tmp_path):
    from radar_activity.fake_radar import build_lab_frame, make_target, make_vitals

    frames = [
        build_lab_frame(n, targets=[make_target(tid=1)], presence=True, vitals=[make_vitals(1)])
        for n in range(1, 4)
    ]
    capture = tmp_path / "lab.bin"
    capture.write_bytes(b"".join(frames))
    return str(capture)


def test_inspect_lab_capture_prints_counts_only_by_default(tmp_path, capsys):
    assert main(["inspect", lab_capture(tmp_path)], open_port=no_port) == 0
    out = capsys.readouterr().out
    assert "lab output (counts only):" in out
    assert "vital-signs packets: 3" in out
    assert "heart/min" not in out and "tracked people per frame" not in out


def test_inspect_targets_and_vitals_flags(tmp_path, capsys):
    rc = main(["inspect", lab_capture(tmp_path), "--targets", "--vitals"], open_port=no_port)
    assert rc == 0
    out = capsys.readouterr().out
    assert "tracked people per frame (showing 3 of 3 frames):" in out
    assert "heart/min" in out


def test_inspect_vitals_on_oob_capture(tmp_path, capsys):
    capture = tmp_path / "cap.bin"
    capture.write_bytes(b"".join(raw for raw, _ in FakeRadar(seed=9).frames(3)))
    main(["inspect", str(capture), "--vitals"], open_port=no_port)
    assert "no vital-signs lab TLVs in this capture" in capsys.readouterr().out


def test_lab_cfg_command_names_not_warned(cfg, capsys):
    text = LOW + "sensorPosition 1 0 0\nvitalsign 10 100\nstaticBoundaryBox -1 1 1 2 0 1\n"
    assert main(["send-config", cfg(text), "--dry-run"], open_port=no_port) == 0
    assert "warning" not in capsys.readouterr().err
