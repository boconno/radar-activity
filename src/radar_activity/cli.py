"""``radar`` command line: ``send-config``, ``capture``, ``inspect`` and ``record``.

No port is opened unless you pass ``--port`` explicitly. There is no default
device path. ``--port`` accepts anything pyserial's ``serial_for_url`` does,
e.g. ``loop://`` for a local loopback test.
"""

from __future__ import annotations

import argparse
import codecs
import logging
import signal
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from radar_activity.capture import (
    DATA_BAUD,
    inspect_capture,
    points_lines,
    range_histogram_lines,
    run_capture,
    run_inspect,
)
from radar_activity.cli_config import (
    CLI_BAUD,
    DEFAULT_TERMINATOR,
    DEFAULT_TIMEOUT_S,
    ConfigError,
    parse_cfg,
    send_config,
    unknown_commands,
)
from radar_activity.duty_cycle import check_duty_cycle
from radar_activity.recorder import (
    EXIT_NEEDS_POWER_CYCLE,
    Recorder,
    RecorderSettings,
    needs_power_cycle,
)
from radar_activity.tlv_parser import FRAME_HEADER_LEN
from radar_activity.tracking import (
    lab_summary_lines,
    targets_lines,
    vitals_lines,
    vitals_readings,
)

DEFAULT_SAVE_DIR = Path("data/raw")

OpenPort = Callable[[str, int], Any]


def open_serial(url: str, baud: int) -> Any:
    import serial  # imported lazily so --dry-run never touches pyserial

    return serial.serial_for_url(url, baudrate=baud, timeout=0.05)


def _terminator(s: str) -> str:
    """Accept escapes on the command line: --terminator '\\r\\n'."""
    return codecs.decode(s, "unicode_escape")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="radar", description="Configure and read a TI IWR6843AOP.")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("send-config", help="send a TI .cfg file to the CLI port")
    s.add_argument("cfg", type=Path)
    s.add_argument("--port", help="CLI port (required unless --dry-run)")
    s.add_argument("--baud", type=int, default=CLI_BAUD)
    s.add_argument(
        "--terminator",
        type=_terminator,
        default=DEFAULT_TERMINATOR,
        help=r"line terminator; escapes allowed, e.g. '\r\n' (default: '\n')",
    )
    s.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="seconds per command")
    s.add_argument("--dry-run", action="store_true", help="print what would be sent; no port")
    s.add_argument("--force", action="store_true", help="send even if the duty-cycle check fails")

    c = sub.add_parser("capture", help="read frames from the data port")
    c.add_argument("--port", required=True, help="data port")
    c.add_argument("--baud", type=int, default=DATA_BAUD)
    c.add_argument("--duration", type=float, help="seconds to capture (default: until Ctrl-C)")
    c.add_argument("--header-len", type=int, default=FRAME_HEADER_LEN)
    c.add_argument("--save", action="store_true", help="write raw bytes under --save-dir")
    c.add_argument("--save-dir", type=Path, default=DEFAULT_SAVE_DIR)
    c.add_argument("--inspect", action="store_true", help="try header lengths 40 and 44, then exit")
    c.add_argument("--inspect-frames", type=int, default=10)
    c.add_argument("--inspect-timeout", type=float, default=10.0)

    i = sub.add_parser("inspect", help="analyse a saved raw capture offline (reads only FILE)")
    i.add_argument("file", type=Path)
    i.add_argument(
        "--header-len",
        type=int,
        help="header length for the stats (default: the 40/44 test's verdict, else 40)",
    )
    i.add_argument(
        "--points", action="store_true", help="list each frame's points and a range histogram"
    )
    i.add_argument(
        "--targets",
        action="store_true",
        help="vital-signs lab: list tracked people per frame (m; z relative to the sensor)",
    )
    i.add_argument(
        "--vitals",
        action="store_true",
        help="vital-signs lab: list heart and breathing rates (health data: don't paste)",
    )
    i.add_argument(
        "--max-frames",
        type=int,
        default=20,
        help="frames to list with --points/--targets (default 20)",
    )
    r = sub.add_parser(
        "record",
        help="configure the radar and record continuously into hourly files (the Pi service)",
    )
    r.add_argument("--cfg", type=Path, required=True, help="config to send if not streaming")
    r.add_argument("--dir", type=Path, required=True, help="folder for the hourly files")
    r.add_argument("--retention-days", type=int, default=30)
    r.add_argument("--status-dir", type=Path, help="pipeline-monitor status folder")
    r.add_argument(
        "--summary-dir",
        type=lambda v: Path(v) if v else None,  # empty (an unset setting): no summary
        help="pipeline-monitor summary folder (hourly activity totals)",
    )
    r.add_argument(
        "--landing-dir",
        type=lambda v: Path(v) if v else None,
        help="data platform landing folder (hourly activity counts, see landing.py)",
    )
    r.add_argument("--cli-port", help="default: found by USB id (CP2105, interface 0)")
    r.add_argument("--data-port", help="default: found by USB id (CP2105, interface 1)")
    r.add_argument("--silence", type=float, default=60.0, help="seconds without data (default 60)")
    r.add_argument("--duration", type=float, help="stop after this many seconds")

    optional = lambda v: Path(v) if v else None  # noqa: E731 - an unset setting: none
    t = sub.add_parser(
        "transform",
        help="build the dbt models and export the platform mart (the daily Pi timer)",
    )
    t.add_argument("--landing-dir", type=Path, required=True, help="hourly counts folder")
    t.add_argument("--database", type=Path, required=True, help="the domain's DuckDB file")
    t.add_argument("--work-dir", type=Path, required=True, help="dbt's target and log folder")
    t.add_argument("--export-dir", type=optional, help="data platform export folder")
    t.add_argument("--status-dir", type=optional, help="pipeline-monitor status folder")

    b = sub.add_parser(
        "backfill",
        help="land the hourly counts of past capture files (safe to run again)",
    )
    b.add_argument("--raw-dir", type=Path, required=True, help="the recorder's hourly files")
    b.add_argument("--landing-dir", type=Path, required=True, help="hourly counts folder")
    return p


def cmd_transform(args: argparse.Namespace) -> int:
    from radar_activity.transform import TransformSettings, run

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return run(
        TransformSettings(
            landing_dir=args.landing_dir,
            database=args.database,
            work_dir=args.work_dir,
            export_dir=args.export_dir,
            status_dir=args.status_dir,
        )
    )


def cmd_backfill(args: argparse.Namespace) -> int:
    from radar_activity.landing import backfill
    from radar_activity.status import utc_now

    if not args.raw_dir.is_dir():
        print("error: --raw-dir isn't a folder", file=sys.stderr)
        return 2
    landed, skipped = backfill(args.raw_dir, args.landing_dir, utc_now())
    print(f"landed {landed} hours; skipped {skipped} (already landed, or the current hour)")
    return 0


def cmd_record(args: argparse.Namespace, open_port: OpenPort) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("radar.record")
    if args.retention_days < 1:
        print("error: --retention-days must be at least 1", file=sys.stderr)
        return 2

    def on_sigterm(signum: int, frame: object) -> None:
        raise KeyboardInterrupt  # systemctl stop: close the hour cleanly

    signal.signal(signal.SIGTERM, on_sigterm)
    settings = RecorderSettings(
        cfg_path=args.cfg,
        out_dir=args.dir,
        retention_days=args.retention_days,
        status_dir=args.status_dir,
        summary_dir=args.summary_dir,
        landing_dir=args.landing_dir,
        cli_port=args.cli_port,
        data_port=args.data_port,
        silence_seconds=args.silence,
        duration=args.duration,
    )
    try:
        Recorder(settings, open_port).run()
    except Exception as e:
        log.error("stopped: %s: %s", type(e).__name__, e)
        return EXIT_NEEDS_POWER_CYCLE if needs_power_cycle(e) else 1
    return 0


def cmd_send_config(args: argparse.Namespace, open_port: OpenPort) -> int:
    commands = parse_cfg(args.cfg.read_text())
    for command in unknown_commands(commands):
        print(f"warning: not a known command for either firmware: {command!r}", file=sys.stderr)
    allowed, message = check_duty_cycle(commands, force=args.force)
    print(message, file=sys.stdout if allowed else sys.stderr)
    if not allowed:
        return 2
    if args.dry_run:
        for command in commands:
            print(f"would send: {command + args.terminator!r}")
        print(f"dry run: {len(commands)} commands, no port opened")
        return 0
    if not args.port:
        print("error: --port is required unless --dry-run", file=sys.stderr)
        return 2

    port = open_port(args.port, args.baud)
    try:
        send_config(
            port,
            commands,
            terminator=args.terminator,
            timeout=args.timeout,
            on_reply=lambda cmd, lines: print(f"{cmd} -> {' | '.join(lines)}"),
        )
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        port.close()
    print(f"sent {len(commands)} commands")
    return 0


def cmd_capture(args: argparse.Namespace, open_port: OpenPort) -> int:
    port = open_port(args.port, args.baud)
    save_file = None
    try:
        if args.save:
            args.save_dir.mkdir(parents=True, exist_ok=True)
            path = args.save_dir / f"capture-{datetime.now():%Y%m%d-%H%M%S}.bin"
            save_file = path.open("xb")
            print(f"saving raw bytes to {path}")
        if args.inspect:
            report = run_inspect(
                port,
                num_frames=args.inspect_frames,
                timeout=args.inspect_timeout,
                save_file=save_file,
            )
            return 0 if report.verdict is not None else 1
        run_capture(port, duration=args.duration, header_len=args.header_len, save_file=save_file)
        return 0
    finally:
        if save_file is not None:
            save_file.close()
        port.close()


def cmd_inspect(args: argparse.Namespace) -> int:
    data = args.file.read_bytes()  # the only file this command reads
    report = inspect_capture(data, header_len=args.header_len)
    print(f"{args.file}:")
    for line in report.lines():
        print(line)
    if args.points:
        for line in range_histogram_lines(report.parsed):
            print(line)
        for line in points_lines(report.parsed, max_frames=args.max_frames):
            print(line)
    if report.lab:
        for line in lab_summary_lines(report.lab):
            print(line)
    elif args.targets or args.vitals:
        print("no vital-signs lab TLVs in this capture")
    if args.targets and report.lab:
        for line in targets_lines(report.lab, max_frames=args.max_frames):
            print(line)
    if args.vitals and report.lab:
        for line in vitals_lines(vitals_readings(report.lab)):
            print(line)
    return 0 if report.header_test.verdict is not None else 1


def main(argv: list[str] | None = None, open_port: OpenPort = open_serial) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "send-config":
        return cmd_send_config(args, open_port)
    if args.command == "inspect":
        return cmd_inspect(args)
    if args.command == "record":
        return cmd_record(args, open_port)
    if args.command == "transform":
        return cmd_transform(args)
    if args.command == "backfill":
        return cmd_backfill(args)
    return cmd_capture(args, open_port)


if __name__ == "__main__":
    sys.exit(main())
