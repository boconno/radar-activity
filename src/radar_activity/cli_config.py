"""Send a TI mmWave .cfg file to the radar's CLI (config) UART.

Observed on a real IWR6843AOP (see docs/observed_board.md):

- success: the command's output (if any), then ``Done``, then the prompt
  ``mmwDemo:/>`` with no newline
- unknown command: ``'<cmd>' is not recognized as a CLI command``, then the
  prompt. There is NO ``Done`` after an error.
- rejected command: a line starting ``Error:`` (e.g. sensorStart with an
  incomplete config).
- informational lines such as ``Ignored: Sensor is already stopped`` can come
  before ``Done``.
- the board probably echoes the typed command (it appeared after the prompt
  with local echo off). The echo is skipped if present, but never required.

We send one command, read lines until ``Done`` or an error line, and stop at
the first failure.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from typing import Protocol

CLI_BAUD = 115200
DEFAULT_TERMINATOR = "\n"
DEFAULT_TIMEOUT_S = 2.0

DONE = "Done"
# Matched case-insensitively anywhere in a reply line.
OBSERVED_ERROR_MARKERS = ("not recognized", "error")  # seen on the real board
GUESSED_ERROR_MARKERS = ("invalid usage", "exception")  # not yet observed
ERROR_MARKERS = OBSERVED_ERROR_MARKERS + GUESSED_ERROR_MARKERS

# Command names listed by this firmware's `help` output on the real board.
KNOWN_COMMANDS = frozenset(
    [
        "sensorStart",
        "sensorStop",
        "guiMonitor",
        "cfarCfg",
        "multiObjBeamForming",
        "calibDcRangeSig",
        "clutterRemoval",
        "adcbufCfg",
        "compRangeBiasAndRxChanPhase",
        "measureRangeBiasAndRxChanPhase",
        "aoaFovCfg",
        "cfarFovCfg",
        "extendedMaxVelocity",
        "bpmCfg",
        "CQRxSatMonitor",
        "CQSigImgMonitor",
        "analogMonitor",
        "lvdsStreamCfg",
        "configDataPort",
        "queryDemoStatus",
        "calibData",
        "idlePowerCycle",
        "idlePowerDown",
        "help",
        "version",
        "flushCfg",
        "dfeDataOutputMode",
        "channelCfg",
        "adcCfg",
        "profileCfg",
        "chirpCfg",
        "frameCfg",
        "advFrameCfg",
        "subFrameCfg",
        "lowPower",
        "contModeCfg",
        "bpmCfgAdvanced",
    ]
)
# Command names in TI's vital_signs_AOP_6m.cfg (Vital Signs With People
# Tracking lab, Radar Toolbox 4.30) that the OOB firmware's help doesn't list.
# Taken from TI's file, not from the lab firmware's `help` output: replace with
# that list once it has been seen on the board.
LAB_CFG_COMMANDS = frozenset(
    [
        "pmicCfg",
        "dynamicRACfarCfg",
        "staticRACfarCfg",
        "dynamicRangeAngleCfg",
        "dynamic2DAngleCfg",
        "staticRangeAngleCfg",
        "fineMotionCfg",
        "antGeometry0",
        "antGeometry1",
        "antPhaseRot",
        "fovCfg",
        "staticBoundaryBox",
        "boundaryBox",
        "sensorPosition",
        "gatingParam",
        "stateParam",
        "allocationParam",
        "trackingCfg",
        "presenceBoundaryBox",
        "maxAcceleration",
        "vitalsign",
        "VSRangeIdxCfg",
    ]
)
_PROMPT_RE = re.compile(r"^[\w-]*:/>\s*")  # e.g. "mmwDemo:/>"

Clock = Callable[[], float]


class SerialLike(Protocol):
    def read(self, size: int = 1) -> bytes: ...
    def write(self, data: bytes, /) -> int | None: ...


class ConfigError(RuntimeError):
    """A config command did not complete."""

    def __init__(self, command: str, lines: list[str], message: str):
        super().__init__(f"{message}: {command!r} (reply: {lines!r})")
        self.command = command
        self.lines = lines


class CommandFailed(ConfigError):
    """The radar replied with an error line."""


class CommandTimeout(ConfigError):
    """No ``Done`` or error line arrived within the timeout."""


def parse_cfg(text: str) -> list[str]:
    """Return the commands in a .cfg file: ``%`` lines are comments, blanks skipped."""
    commands = []
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("%"):
            commands.append(line)
    return commands


def unknown_commands(commands: Iterable[str]) -> list[str]:
    """Commands not in KNOWN_COMMANDS or LAB_CFG_COMMANDS. Exact, case-sensitive."""
    known = KNOWN_COMMANDS | LAB_CFG_COMMANDS
    return [c for c in commands if c.split()[0] not in known]


def is_error(line: str) -> bool:
    lower = line.lower()
    return any(marker in lower for marker in ERROR_MARKERS)


class LineReader:
    """Accumulates bytes from a port and yields complete lines (``\\r`` or ``\\n``)."""

    def __init__(self, port: SerialLike):
        self.port = port
        self._buf = bytearray()

    def read_line(self, deadline: float, clock: Clock = time.monotonic) -> str | None:
        """Return the next line, or None if ``deadline`` passes first."""
        while True:
            ends = [i for i in (self._buf.find(b"\n"), self._buf.find(b"\r")) if i >= 0]
            if ends:
                i = min(ends)
                line = bytes(self._buf[:i])
                del self._buf[: i + 1]
                return line.decode("ascii", errors="replace")
            if clock() >= deadline:
                return None
            waiting = getattr(self.port, "in_waiting", 0) or 1
            self._buf += self.port.read(waiting)


def _normalise(s: str) -> str:
    return " ".join(s.split())


def send_command(
    port: SerialLike,
    reader: LineReader,
    command: str,
    *,
    terminator: str = DEFAULT_TERMINATOR,
    timeout: float = DEFAULT_TIMEOUT_S,
    clock: Clock = time.monotonic,
) -> list[str]:
    """Send one command and return its reply lines (ending with ``Done``)."""
    port.write((command + terminator).encode("ascii"))
    deadline = clock() + timeout
    lines: list[str] = []
    while True:
        line = reader.read_line(deadline, clock)
        if line is None:
            raise CommandTimeout(command, lines, f"no {DONE!r} within {timeout}s")
        text = _normalise(_PROMPT_RE.sub("", line))
        if not text or text == _normalise(command):
            continue  # blank line, or an echo of our command if the CLI sends one
        lines.append(text)
        if text == DONE:
            return lines
        if is_error(text):
            raise CommandFailed(command, lines, "radar reported an error")


def send_config(
    port: SerialLike,
    commands: Iterable[str],
    *,
    terminator: str = DEFAULT_TERMINATOR,
    timeout: float = DEFAULT_TIMEOUT_S,
    clock: Clock = time.monotonic,
    on_reply: Callable[[str, list[str]], None] | None = None,
) -> None:
    """Send commands in order; raise ConfigError at the first failure."""
    reset = getattr(port, "reset_input_buffer", None)
    if reset is not None:
        reset()  # drop stale output so an old "Done" can't satisfy the first command
    reader = LineReader(port)
    for command in commands:
        lines = send_command(
            port, reader, command, terminator=terminator, timeout=timeout, clock=clock
        )
        if on_reply is not None:
            on_reply(command, lines)
