"""Decode the Vital Signs With People Tracking lab's TLVs. Pure functions, no I/O.

Formats come from TI's docs and visualizer code (Radar Toolbox 4.30:
``Understanding_UART_Data_Output_Format.html``, the lab's user guide and
``Applications_Visualizer/common/parseTLVs.py``). NONE OF THIS HAS BEEN SEEN ON
THE REAL BOARD YET; see docs/observed_board.md once it has.

- 1010 target list: 112 bytes per target: uint32 tid, float32 pos x/y/z (m),
  vel x/y/z (m/s), acc x/y/z (m/s^2), ec[16] (covariance, dropped here),
  gating gain, confidence. TI calls these world coordinates, but OBSERVED
  2026-12-06 (docs/observed_board.md): z is relative to the sensor's height,
  not the floor. A walking person's target z (~0) matched their points'
  sensor-frame z (mean -0.01 over 15884 points), despite
  ``sensorPosition 1.02 0 0``. x = left/right, y = out of the face.
- 1011 target index: one uint8 per point of the PREVIOUS frame: the track ID
  that point was assigned to, or 253/254/255 (weak SNR / outside the boundary
  box / noise).
- 1012 target height: 12 bytes per target: uint32 tid, float32 max z, min z.
  In TI's parser; the lab guide doesn't list it, so it may never appear.
- 1021 presence: one uint32, 1 = someone in ``presenceBoundaryBox``.
- 1040 vital signs: 136 bytes: uint16 target id, uint16 range bin, float32
  breathing deviation, heart rate, breathing rate, heart waveform[15],
  breathing waveform[15]. Sent every ``vitalsign`` refresh frames (15 in TI's
  cfg, ~1.35 s at 90 ms frames). Rates are presumably per minute.

Vital signs are health data: captures stay under data/ and the per-reading
output (``vitals_lines``) is for the user's own terminal. ``lab_summary_lines``
holds counts only.
"""

from __future__ import annotations

import struct
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from statistics import median

from radar_activity.tlv_parser import (
    TLV_COMPRESSED_POINTS,
    TLV_PRESENCE,
    TLV_TARGET_HEIGHT,
    TLV_TARGET_INDEX,
    TLV_TARGET_LIST,
    TLV_VITAL_SIGNS,
    CorruptFrameError,
    Frame,
)

TARGET_STRUCT = struct.Struct("<I27f")  # tid, pos3, vel3, acc3, ec[16], gain, confidence
HEIGHT_STRUCT = struct.Struct("<I2f")  # tid, max z, min z
PRESENCE_STRUCT = struct.Struct("<I")
VITALS_WAVEFORM_LEN = 15
VITALS_STRUCT = struct.Struct(f"<2H3f{VITALS_WAVEFORM_LEN}f{VITALS_WAVEFORM_LEN}f")
assert TARGET_STRUCT.size == 112 and VITALS_STRUCT.size == 136

LAB_TLV_TYPES = frozenset(
    {
        TLV_TARGET_LIST,
        TLV_TARGET_INDEX,
        TLV_TARGET_HEIGHT,
        TLV_COMPRESSED_POINTS,
        TLV_PRESENCE,
        TLV_VITAL_SIGNS,
    }
)

# Target index values that aren't track IDs.
INDEX_WEAK_SNR = 253
INDEX_OUTSIDE_BOX = 254
INDEX_NOISE = 255

# TI's visualizer: median of the last 10 heart rates; breathing deviation below
# 0.02 is shown as "Holding Breath", and 0 (or no tracks) as "No Patient".
HEART_RATE_MEDIAN_OF = 10
BREATHING_DEVIATION_MIN = 0.02


@dataclass(frozen=True, slots=True)
class Target:
    tid: int
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    ax: float
    ay: float
    az: float
    gating_gain: float
    confidence: float

    @property
    def speed(self) -> float:
        return (self.vx**2 + self.vy**2 + self.vz**2) ** 0.5


@dataclass(frozen=True, slots=True)
class TargetHeight:
    tid: int
    max_z: float
    min_z: float


@dataclass(frozen=True, slots=True)
class VitalSigns:
    target_id: int
    range_bin: int
    breathing_deviation: float
    heart_rate: float
    breathing_rate: float
    heart_waveform: tuple[float, ...]
    breathing_waveform: tuple[float, ...]


@dataclass(slots=True)
class LabOutput:
    """Everything the lab sent in one frame. Missing TLVs give empty/None fields."""

    frame_number: int
    targets: list[Target] = field(default_factory=list)
    target_index: bytes | None = None
    heights: list[TargetHeight] = field(default_factory=list)
    presence: bool | None = None
    vitals: list[VitalSigns] = field(default_factory=list)


def _check_multiple(payload: bytes, size: int, what: str) -> None:
    if len(payload) % size:
        raise CorruptFrameError(f"{what} payload length {len(payload)} is not a multiple of {size}")


def parse_targets(payload: bytes) -> list[Target]:
    _check_multiple(payload, TARGET_STRUCT.size, "target list")
    out = []
    for v in TARGET_STRUCT.iter_unpack(payload):
        tid, *motion = v[:10]
        out.append(Target(tid, *motion, gating_gain=v[26], confidence=v[27]))
    return out


def parse_heights(payload: bytes) -> list[TargetHeight]:
    _check_multiple(payload, HEIGHT_STRUCT.size, "target height")
    return [TargetHeight(*v) for v in HEIGHT_STRUCT.iter_unpack(payload)]


def parse_presence(payload: bytes) -> bool:
    if len(payload) != PRESENCE_STRUCT.size:
        raise CorruptFrameError(f"presence payload length {len(payload)}, expected 4")
    return PRESENCE_STRUCT.unpack(payload)[0] != 0


def parse_vital_signs(payload: bytes) -> VitalSigns:
    if len(payload) != VITALS_STRUCT.size:
        raise CorruptFrameError(
            f"vital signs payload length {len(payload)}, expected {VITALS_STRUCT.size}"
        )
    v = VITALS_STRUCT.unpack(payload)
    n = VITALS_WAVEFORM_LEN
    return VitalSigns(
        target_id=v[0],
        range_bin=v[1],
        breathing_deviation=v[2],
        heart_rate=v[3],
        breathing_rate=v[4],
        heart_waveform=tuple(v[5 : 5 + n]),
        breathing_waveform=tuple(v[5 + n : 5 + 2 * n]),
    )


def decode_lab(frame: Frame) -> LabOutput:
    """Decode the lab TLVs in ``frame``. Raises CorruptFrameError on bad lengths."""
    out = LabOutput(frame_number=frame.header.frame_number)
    for tlv in frame.tlvs:
        if tlv.type == TLV_TARGET_LIST:
            out.targets.extend(parse_targets(tlv.payload))
        elif tlv.type == TLV_TARGET_INDEX:
            out.target_index = tlv.payload
        elif tlv.type == TLV_TARGET_HEIGHT:
            out.heights.extend(parse_heights(tlv.payload))
        elif tlv.type == TLV_PRESENCE:
            out.presence = parse_presence(tlv.payload)
        elif tlv.type == TLV_VITAL_SIGNS:
            out.vitals.append(parse_vital_signs(tlv.payload))
    return out


def is_lab_frame(frame: Frame) -> bool:
    return any(t.type in LAB_TLV_TYPES for t in frame.tlvs)


# --- vital-signs smoothing ----------------------------------------------------

STATUS_NO_PERSON = "no person"
STATUS_UPDATING = "updating"
STATUS_BREATHING = "breathing"
STATUS_LOW_BREATHING = "low breathing motion"


@dataclass(frozen=True, slots=True)
class VitalsReading:
    frame_number: int
    target_id: int
    status: str
    heart_rate: float | None  # median of the last HEART_RATE_MEDIAN_OF values
    breathing_rate: float | None
    breathing_deviation: float
    range_bin: int = 0  # distance slice the lab measured (~8.4 cm each, TI's default chirp)


class VitalsSmoother:
    """Turns raw vital-signs packets into readings, following TI's visualizer.

    - deviation 0, or no tracks in the frame: no person, no values
    - otherwise heart rate = median of this target's last 10 heart rates
      ("updating" while that median is 0)
    - deviation < 0.02: breathing too small to measure (TI calls it "Holding
      Breath"), no breathing rate
    """

    def __init__(self, median_of: int = HEART_RATE_MEDIAN_OF):
        self._heart: defaultdict[int, deque[float]] = defaultdict(lambda: deque(maxlen=median_of))

    def update(self, out: LabOutput) -> list[VitalsReading]:
        readings = []
        for v in out.vitals:
            history = self._heart[v.target_id]
            history.append(v.heart_rate)
            heart = median(history)
            if v.breathing_deviation == 0 or not out.targets:
                status, hr, br = STATUS_NO_PERSON, None, None
            elif heart == 0:
                status, hr, br = STATUS_UPDATING, None, None
            elif v.breathing_deviation < BREATHING_DEVIATION_MIN:
                status, hr, br = STATUS_LOW_BREATHING, heart, None
            elif v.breathing_rate == 0:
                status, hr, br = STATUS_UPDATING, heart, None
            else:
                status, hr, br = STATUS_BREATHING, heart, v.breathing_rate
            readings.append(
                VitalsReading(
                    out.frame_number,
                    v.target_id,
                    status,
                    hr,
                    br,
                    v.breathing_deviation,
                    v.range_bin,
                )
            )
        return readings


def vitals_readings(outputs: Iterable[LabOutput]) -> list[VitalsReading]:
    smoother = VitalsSmoother()
    return [r for out in outputs for r in smoother.update(out)]


# --- text output --------------------------------------------------------------


def _fmt(value: float | None, width: int) -> str:
    return f"{value:{width}.1f}" if value is not None else f"{'-':>{width}}"


def vitals_lines(readings: list[VitalsReading]) -> list[str]:
    """One line per vital-signs packet. Health data: for the user's own terminal."""
    if not readings:
        return ["vital signs: none in this capture"]
    out = [
        f"vital signs ({len(readings)} packets; heart rate = median of last "
        f"{HEART_RATE_MEDIAN_OF}; rough, not medical):",
        f"  {'frame':>7} {'target':>6} {'bin':>4} {'heart/min':>9} {'breaths/min':>11} "
        f"{'deviation':>9}  status",
    ]
    for r in readings:
        out.append(
            f"  {r.frame_number:7d} {r.target_id:6d} {r.range_bin:4d} {_fmt(r.heart_rate, 9)} "
            f"{_fmt(r.breathing_rate, 11)} {r.breathing_deviation:9.3f}  {r.status}"
        )
    return out


def targets_lines(outputs: list[LabOutput], max_frames: int | None = None) -> list[str]:
    """Per frame: presence flag and each tracked person (z relative to sensor height)."""
    shown = outputs if max_frames is None else outputs[:max_frames]
    out = [f"tracked people per frame (showing {len(shown)} of {len(outputs)} frames):"]
    for o in shown:
        presence = {None: "-", True: "yes", False: "no"}[o.presence]
        out.append(f"frame {o.frame_number}: {len(o.targets)} targets, presence {presence}")
        if o.targets:
            out.append(f"  {'id':>4} {'x':>7} {'y':>7} {'z':>7} {'speed':>6} {'conf':>5}")
            for t in o.targets:
                out.append(
                    f"  {t.tid:4d} {t.x:7.2f} {t.y:7.2f} {t.z:7.2f} {t.speed:6.2f} "
                    f"{t.confidence:5.2f}"
                )
    return out


def lab_summary_lines(outputs: list[LabOutput]) -> list[str]:
    """Counts only (no positions, no vital-sign values): safe to paste."""
    readings = vitals_readings(outputs)
    with_targets = sum(1 for o in outputs if o.targets)
    most = max((len(o.targets) for o in outputs), default=0)
    presence = Counter(o.presence for o in outputs)
    ids = sorted({t.tid for o in outputs for t in o.targets})
    statuses = Counter(r.status for r in readings)
    status_text = ", ".join(f"{s}: {n}" for s, n in sorted(statuses.items())) or "none"
    lines = [
        "lab output (counts only):",
        f"  frames with targets: {with_targets}/{len(outputs)} (most at once: {most}; "
        f"track IDs seen: {len(ids)})",
        f"  presence flag: yes {presence[True]}, no {presence[False]}, not sent {presence[None]}",
        f"  vital-signs packets: {len(readings)} ({status_text})",
    ]
    if readings:
        bins = Counter(r.range_bin for r in readings)
        lines.append(
            "  vital-signs range bins (bin: packets): "
            + ", ".join(f"{b}: {n}" for b, n in sorted(bins.items()))
        )
        lines.append("  vital-signs status over time (first frame: status x packets [range bins]):")
        for first, status, n, run_bins in status_runs(readings):
            lines.append(f"    {first}: {status} x{n} [{_bin_span(run_bins)}]")
    return lines


def _bin_span(bins: list[int]) -> str:
    lo, hi = min(bins), max(bins)
    return str(lo) if lo == hi else f"{lo}-{hi}"


def status_runs(readings: list[VitalsReading]) -> list[tuple[int, str, int, list[int]]]:
    """Consecutive packets with the same status: (first frame, status, count, range bins)."""
    runs: list[tuple[int, str, int, list[int]]] = []
    for r in readings:
        if runs and runs[-1][1] == r.status:
            first, status, n, bins = runs[-1]
            runs[-1] = (first, status, n + 1, [*bins, r.range_bin])
        else:
            runs.append((r.frame_number, r.status, 1, [r.range_bin]))
    return runs
