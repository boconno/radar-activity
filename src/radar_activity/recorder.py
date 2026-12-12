"""Always-on recorder: configure the radar, then save its raw output in hourly files.

Run by the ``radar-recorder`` service on the Pi (deploy/raspberry-pi/). In order:

1. Find the CP2105's two ports (``/dev/serial/by-id/*CP2105*-if00-port0`` is the CLI
   port, ``-if01-`` the data port, verified 2026-11-21) unless they are given.
2. Listen on the data port for a few seconds. If frames arrive, the radar is already
   configured (e.g. the service restarted while the board kept running): just record.
   Otherwise send the .cfg, after the same duty-cycle check as ``send-config``. The lab
   needs a power-cycled board for a new config, so a failed config is reported, not retried
   in a loop here.
3. Append every byte to ``<dir>/capture-YYYYMMDDTHHZ.bin`` (UTC hour, mode 0600 via the
   service's umask). At each new hour: close the file, report the hour to pipeline-monitor
   (its status, and the hour's activity totals: see summary.py), delete files older than
   the retention period.
4. If no bytes arrive for ``silence_seconds``, send the config once more (the board may
   have restarted). If it stays silent, raise ``NoRadarData``: the service exits and
   systemd restarts it.

Logs hold counts, file names and exception class names only: no radar data.
"""

from __future__ import annotations

import glob
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from radar_activity.capture import DATA_BAUD, Clock, ReadablePort, _read_chunk
from radar_activity.cli_config import CLI_BAUD, ConfigError, parse_cfg, send_config
from radar_activity.duty_cycle import check_duty_cycle
from radar_activity.landing import append_hour
from radar_activity.status import Now, StatusFile, utc_now
from radar_activity.summary import HourActivity, SummaryFile
from radar_activity.tlv_parser import FrameStream

log = logging.getLogger(__name__)

CLI_PORT_GLOB = "/dev/serial/by-id/*CP2105*-if00-port0"
DATA_PORT_GLOB = "/dev/serial/by-id/*CP2105*-if01-port0"
FILE_RE = re.compile(r"^capture-(\d{8}T\d{2})Z\.bin$")
HOUR_FORMAT = "%Y%m%dT%H"

OpenPort = Callable[[str, int], Any]


class RecorderError(RuntimeError):
    """Base class; the class name goes into the status file as ``error_type``."""


class PortNotFound(RecorderError):
    pass


class ConfigRefused(RecorderError):
    """The duty-cycle check refused the config."""


class NoRadarData(RecorderError):
    """The data port stayed silent, even after sending the config again."""


# Exit status of `radar record` when only cutting the radar's power will help: it stayed
# silent after a resend, or didn't complete a config command (the lab firmware takes a
# config once per power-up). systemd then starts radar-usb-reset.service (OnFailure=),
# which power-cycles the USB ports; see deploy/raspberry-pi/README.md.
EXIT_NEEDS_POWER_CYCLE = 3


def needs_power_cycle(error: Exception) -> bool:
    return isinstance(error, NoRadarData | ConfigError)


@dataclass
class RecorderSettings:
    cfg_path: Path
    out_dir: Path
    retention_days: int = 30
    status_dir: Path | None = None
    summary_dir: Path | None = None
    landing_dir: Path | None = None  # hourly counts for the data platform (landing.py)
    cli_port: str | None = None
    data_port: str | None = None
    probe_seconds: float = 3.0
    silence_seconds: float = 60.0
    flush_seconds: float = 10.0
    duration: float | None = None  # stop after this many seconds (tests, manual runs)


def find_ports(globber: Callable[[str], list[str]] = glob.glob) -> tuple[str, str]:
    """The radar's (CLI, data) ports by USB id. Exactly one of each must be present."""
    cli, data = sorted(globber(CLI_PORT_GLOB)), sorted(globber(DATA_PORT_GLOB))
    if len(cli) != 1 or len(data) != 1:
        raise PortNotFound(f"expected one radar, found {len(cli)} CLI and {len(data)} data ports")
    return cli[0], data[0]


def hour_key(t: datetime) -> str:
    return t.strftime(HOUR_FORMAT)


def prune(out_dir: Path, now: datetime, retention_days: int) -> list[Path]:
    """Delete capture files whose hour is older than ``retention_days``. Returns them."""
    cutoff = hour_key(now - timedelta(days=retention_days))
    removed = []
    for path in sorted(out_dir.iterdir()):
        m = FILE_RE.match(path.name)
        if m and m.group(1) < cutoff:  # same-format keys sort chronologically
            path.unlink()
            removed.append(path)
    return removed


@dataclass
class Hour:
    key: str
    started_at: datetime
    file: BinaryIO
    frames: int = 0
    bytes: int = 0
    activity: HourActivity = field(default_factory=HourActivity)


@dataclass
class Recorder:
    settings: RecorderSettings
    open_port: OpenPort
    clock: Clock = time.monotonic
    now: Now = utc_now
    globber: Callable[[str], list[str]] = glob.glob
    status: StatusFile = field(init=False)
    summary: SummaryFile = field(init=False)
    stream: FrameStream = field(default_factory=FrameStream, init=False)
    hour: Hour | None = field(default=None, init=False)
    hours_completed: int = field(default=0, init=False)
    configs_sent: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.status = StatusFile(self.settings.status_dir, now=self.now)
        self.summary = SummaryFile(self.settings.summary_dir, now=self.now)

    # --- radar ---------------------------------------------------------------------

    def _commands(self) -> list[str]:
        commands = parse_cfg(self.settings.cfg_path.read_text())
        allowed, message = check_duty_cycle(commands)
        log.info("%s", message)
        if not allowed:
            raise ConfigRefused("duty-cycle check refused the config")
        return commands

    def configure(self, cli_port: str, commands: list[str]) -> None:
        port = self.open_port(cli_port, CLI_BAUD)
        try:
            send_config(port, commands, clock=self.clock)
        finally:
            port.close()
        self.configs_sent += 1
        log.info("sent %d config commands", len(commands))

    def _probe(self, port: ReadablePort) -> bytes:
        """Read for probe_seconds, or until a complete frame arrives."""
        probe = FrameStream()
        data = bytearray()
        deadline = self.clock() + self.settings.probe_seconds
        while self.clock() < deadline:
            chunk = _read_chunk(port)
            if chunk:
                data += chunk
                if probe.feed(chunk):
                    break
        return bytes(data)

    # --- files ---------------------------------------------------------------------

    def _open_hour(self, t: datetime) -> None:
        key = hour_key(t)
        path = self.settings.out_dir / f"capture-{key}Z.bin"
        self.hour = Hour(key=key, started_at=t, file=path.open("ab"))
        self.status.start_run(t)
        log.info("recording to %s", path.name)

    def _close_hour(
        self,
        t: datetime,
        status: str | None = None,
        failed_step: str | None = None,
        error_type: str | None = None,
    ) -> None:
        """Close the current hour. Without ``status``: success if any frame was recorded."""
        hour, self.hour = self.hour, None
        if hour is None:
            return
        hour.file.close()
        if status is None:
            ok = hour.frames > 0
            status = "success" if ok else "failure"
            if not ok:
                failed_step, error_type = "record", NoRadarData.__name__
        self.status.finish_run(t, status, hour.frames, failed_step, error_type)
        self.summary.add_hour(hour.started_at, hour.activity)
        append_hour(self.settings.landing_dir, hour.started_at, hour.frames, hour.activity)
        log.info("hour %s: %d frames, %d bytes, %s", hour.key, hour.frames, hour.bytes, status)

    def _write(self, data: bytes) -> None:
        t = self.now()
        if self.hour is not None and hour_key(t) != self.hour.key:
            self._close_hour(t)  # no frames in the hour = failure: the radar wasn't streaming
            self.hours_completed += 1
            for path in prune(self.settings.out_dir, t, self.settings.retention_days):
                log.info("deleted %s (older than %d days)", path.name, self.settings.retention_days)
        if self.hour is None:
            self._open_hour(t)
        assert self.hour is not None
        if data:
            self.hour.file.write(data)
            self.hour.bytes += len(data)
            frames = self.stream.feed(data)
            self.hour.frames += len(frames)
            self.hour.activity.observe(frames)
            self.status.update_running(self.hour.frames)

    # --- main loop -----------------------------------------------------------------

    def run(self) -> None:
        s = self.settings
        s.out_dir.mkdir(parents=True, exist_ok=True)
        if s.landing_dir is not None:
            s.landing_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        start = self.clock()
        step = "find_ports"
        self._open_hour(self.now())
        data_port = None
        try:
            if s.cli_port and s.data_port:
                cli_port, data_port_name = s.cli_port, s.data_port
            else:
                cli_port, data_port_name = find_ports(self.globber)
            step = "configure"
            commands = self._commands()
            data_port = self.open_port(data_port_name, DATA_BAUD)
            first = self._probe(data_port)
            if FrameStream().feed(first):
                log.info("radar already streaming: not sending the config")
            else:
                self.configure(cli_port, commands)
            step = "record"
            self._write(first)
            last_data = last_flush = self.clock()
            resent = False
            while s.duration is None or self.clock() - start < s.duration:
                chunk = _read_chunk(data_port)
                now = self.clock()
                if chunk:
                    last_data, resent = now, False
                    self._write(chunk)
                elif now - last_data >= s.silence_seconds:
                    if resent:
                        raise NoRadarData(f"no data for {s.silence_seconds:g} s after re-sending")
                    log.warning("no data for %g s: sending the config again", s.silence_seconds)
                    step = "configure"
                    self.configure(cli_port, commands)
                    step = "record"
                    last_data, resent = self.clock(), True
                else:
                    self._write(b"")  # still rotate on the hour while waiting
                if self.hour is not None and now - last_flush >= s.flush_seconds:
                    self.hour.file.flush()
                    last_flush = now
        except KeyboardInterrupt:  # Ctrl-C, or SIGTERM from systemd (see cli.cmd_record)
            frames = self.hour.frames if self.hour else 0
            self._close_hour(self.now(), "success" if frames else "canceled")
            return
        except Exception as e:
            self._close_hour(self.now(), "failure", step, type(e).__name__)
            raise
        finally:
            if data_port is not None:
                data_port.close()
        self._close_hour(self.now())
