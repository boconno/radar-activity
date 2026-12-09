"""Read the radar's data UART (live stats, header-length inspection) and inspect saved captures."""

from __future__ import annotations

import math
import struct
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import BinaryIO, Protocol

from radar_activity.tlv_parser import (
    FRAME_HEADER_LEN,
    MAGIC_WORD,
    MAX_FRAME_LEN,
    PACKET_ALIGN,
    POINT_TLV_TYPES,
    TLV_HEADER_LEN,
    TLV_VITAL_SIGNS,
    CorruptFrameError,
    DetectedPoint,
    Frame,
    FrameError,
    FrameStream,
    parse_frame,
)
from radar_activity.tracking import LabOutput, decode_lab, is_lab_frame

DATA_BAUD = 921600
READ_SIZE = 4096
INSPECT_HEADER_LENS = (40, 44)

# Fixed offsets in the header. These are the same whichever header length is right.
_OFF_TOTAL_LEN = 12
_OFF_NUM_TLVS = 32

Clock = Callable[[], float]
Out = Callable[[str], None]


class ReadablePort(Protocol):
    def read(self, size: int = 1) -> bytes: ...


def _read_chunk(port: ReadablePort) -> bytes:
    waiting = getattr(port, "in_waiting", 0)
    return port.read(min(waiting, MAX_FRAME_LEN) if waiting else READ_SIZE)


def has_points_tlv(frame: Frame) -> bool:
    """A point cloud TLV: OOB detected points (1) or the lab's compressed points (1020)."""
    return any(t.type in POINT_TLV_TYPES for t in frame.tlvs)


@dataclass
class CaptureStats:
    bytes_read: int = 0
    frames: int = 0
    points: int = 0
    no_points_tlv: int = 0  # frames with no type-1 TLV at all
    missing_points_tlv: int = 0  # ...of which the header claims num_detected_obj > 0
    dropped_bytes: int = 0
    corrupt_frames: int = 0
    length_mismatches: int = 0  # TLVs ran past total_packet_len; recovered
    lab_frames: int = 0  # frames with any vital-signs-lab TLV
    vitals_packets: int = 0

    def summary(self) -> str:
        text = (
            f"{self.frames} frames, {self.points} points, {self.bytes_read} bytes | "
            f"no points TLV: {self.no_points_tlv} "
            f"({self.missing_points_tlv} with num_detected_obj > 0) | "
            f"corrupt: {self.corrupt_frames}, dropped bytes: {self.dropped_bytes}"
        )
        if self.length_mismatches:
            text += f", length mismatches: {self.length_mismatches}"
        if self.lab_frames:
            text += f" | lab frames: {self.lab_frames}, vital-signs packets: {self.vitals_packets}"
        return text


def run_capture(
    port: ReadablePort,
    *,
    duration: float | None = None,
    max_frames: int | None = None,
    header_len: int = FRAME_HEADER_LEN,
    save_file: BinaryIO | None = None,
    report_interval: float = 1.0,
    out: Out = print,
    clock: Clock = time.monotonic,
) -> CaptureStats:
    """Read frames until ``duration`` seconds, ``max_frames``, or Ctrl-C."""
    stream = FrameStream(header_len=header_len)
    stats = CaptureStats()
    start = last_report = clock()
    frames_at_report = points_at_report = 0
    warned = False
    try:
        while True:
            now = clock()
            if duration is not None and now - start >= duration:
                break
            if max_frames is not None and stats.frames >= max_frames:
                break
            chunk = _read_chunk(port)
            if chunk:
                stats.bytes_read += len(chunk)
                if save_file is not None:
                    save_file.write(chunk)
                for frame in stream.feed(chunk):
                    stats.frames += 1
                    stats.points += len(frame.points)
                    if is_lab_frame(frame):
                        stats.lab_frames += 1
                        stats.vitals_packets += sum(
                            1 for t in frame.tlvs if t.type == TLV_VITAL_SIGNS
                        )
                    if not has_points_tlv(frame):
                        stats.no_points_tlv += 1
                        if frame.header.num_detected_obj > 0:
                            stats.missing_points_tlv += 1
                            if not warned:
                                out(
                                    f"WARNING: frame {frame.header.frame_number} header "
                                    f"reports {frame.header.num_detected_obj} points but "
                                    "has no points TLV (is point output disabled in the "
                                    "cfg?). Further occurrences are counted below."
                                )
                                warned = True
            stats.dropped_bytes = stream.dropped_bytes
            stats.corrupt_frames = stream.corrupt_frames
            stats.length_mismatches = stream.length_mismatches
            if now - last_report >= report_interval:
                dt = now - last_report
                fps = (stats.frames - frames_at_report) / dt
                pps = (stats.points - points_at_report) / dt
                out(f"{fps:6.1f} frames/s {pps:8.1f} points/s | {stats.summary()}")
                last_report, frames_at_report, points_at_report = now, stats.frames, stats.points
    except KeyboardInterrupt:
        pass
    out(f"done: {stats.summary()}")
    if stats.bytes_read == 0:
        out(
            "WARNING: no data at all from the radar. It isn't running: send the config "
            "(after unplugging and replugging the board), then capture again."
        )
    return stats


# --- header-length inspection ----------------------------------------------


def split_frames(buf: bytes, max_frames: int | None = None) -> list[bytes]:
    """Cut complete frames out of ``buf`` using the magic word and total_packet_len.

    total_packet_len sits at a fixed offset, so this does not depend on the
    header length under test.
    """
    frames: list[bytes] = []
    pos = 0
    while max_frames is None or len(frames) < max_frames:
        i = buf.find(MAGIC_WORD, pos)
        if i < 0 or i + _OFF_TOTAL_LEN + 4 > len(buf):
            break
        (total,) = struct.unpack_from("<I", buf, i + _OFF_TOTAL_LEN)
        if not FRAME_HEADER_LEN <= total <= MAX_FRAME_LEN:
            pos = i + 1
            continue
        if i + total > len(buf):
            break
        frames.append(bytes(buf[i : i + total]))
        pos = i + total
    return frames


def check_frame(raw: bytes, header_len: int) -> str | None:
    """Return None if ``raw`` parses cleanly with ``header_len``, else the reason."""
    try:
        frame = parse_frame(raw, header_len=header_len)
    except FrameError as e:
        return f"{type(e).__name__}: {e}"
    if any(t.type == 0 for t in frame.tlvs):
        return "TLV type 0 (likely misaligned)"
    if frame.header.num_detected_obj > 0 and not has_points_tlv(frame):
        return f"num_detected_obj={frame.header.num_detected_obj} but no points TLV"
    used = header_len + sum(TLV_HEADER_LEN + len(t.payload) for t in frame.tlvs)
    trailing = frame.header.total_packet_len - used
    if trailing >= PACKET_ALIGN:
        return f"{trailing} trailing bytes after TLVs (expected < {PACKET_ALIGN} padding)"
    return None


@dataclass
class InspectReport:
    frames: int
    informative: int  # frames with num_tlvs > 0; empty frames fit any header length
    clean: dict[int, int] = field(default_factory=dict)
    first_error: dict[int, str] = field(default_factory=dict)
    verdict: int | None = None

    def lines(self) -> list[str]:
        out = [f"inspected {self.frames} frames ({self.informative} with TLVs)"]
        for n, ok in self.clean.items():
            line = f"  header_len={n}: {ok}/{self.informative} parse cleanly"
            if n in self.first_error:
                line += f"; first failure: {self.first_error[n]}"
            out.append(line)
        if self.frames == 0:
            out.append("verdict: no complete frames received (is the radar running?)")
        elif self.verdict is not None:
            out.append(f"verdict: header_len={self.verdict} parses cleanly")
        else:
            out.append("verdict: inconclusive (need frames with TLVs that fit exactly one length)")
        return out


def inspect_frames(
    frames: list[bytes], header_lens: tuple[int, ...] = INSPECT_HEADER_LENS
) -> InspectReport:
    informative = [f for f in frames if struct.unpack_from("<I", f, _OFF_NUM_TLVS)[0] > 0]
    report = InspectReport(frames=len(frames), informative=len(informative))
    for n in header_lens:
        report.clean[n] = 0
        for raw in informative:
            reason = check_frame(raw, n)
            if reason is None:
                report.clean[n] += 1
            else:
                report.first_error.setdefault(n, reason)
    if informative:
        winners = [n for n, ok in report.clean.items() if ok == len(informative)]
        others_clean = sum(ok for n, ok in report.clean.items() if n not in winners)
        if len(winners) == 1 and others_clean == 0:
            report.verdict = winners[0]
    return report


def run_inspect(
    port: ReadablePort,
    *,
    num_frames: int = 10,
    timeout: float = 10.0,
    save_file: BinaryIO | None = None,
    out: Out = print,
    clock: Clock = time.monotonic,
) -> InspectReport:
    """Collect the first ``num_frames`` frames (or until timeout) and inspect them."""
    buf = bytearray()
    deadline = clock() + timeout
    while clock() < deadline and len(split_frames(buf, num_frames)) < num_frames:
        chunk = _read_chunk(port)
        if chunk:
            buf += chunk
            if save_file is not None:
                save_file.write(chunk)
    report = inspect_frames(split_frames(bytes(buf), num_frames))
    for line in report.lines():
        out(line)
    return report


# --- offline inspection of a saved capture -----------------------------------


@dataclass
class CaptureFileReport:
    size: int
    header_test: InspectReport
    header_len: int  # length used for the stats below
    header_len_source: str
    frames: int = 0
    tlv_types: Counter[int] = field(default_factory=Counter)
    points_per_frame: list[int] = field(default_factory=list)
    no_points_tlv: int = 0
    missing_points_tlv: list[int] = field(default_factory=list)  # frame numbers
    corrupt_frames: int = 0
    dropped_bytes: int = 0
    length_mismatches: int = 0
    parsed: list[Frame] = field(default_factory=list, repr=False)
    lab: list[LabOutput] = field(default_factory=list, repr=False)
    lab_decode_errors: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"{self.size} bytes", "header length test (40 vs 44):"]
        out += ["  " + line for line in self.header_test.lines()]
        out.append(f"stats below use header_len={self.header_len} ({self.header_len_source})")
        out.append(
            f"frames parsed: {self.frames} (corrupt: {self.corrupt_frames}, "
            f"dropped bytes: {self.dropped_bytes}, length mismatches: {self.length_mismatches})"
        )
        types = ", ".join(f"{t}: {n}" for t, n in sorted(self.tlv_types.items())) or "none"
        out.append(f"TLV types seen (type: frames containing it): {types}")
        if self.points_per_frame:
            p = self.points_per_frame
            zero = sum(1 for n in p if n == 0)
            out.append(
                f"points per frame: min {min(p)}, mean {sum(p) / len(p):.1f}, max {max(p)}; "
                f"{zero} frames with 0 points"
            )
        out.append(f"frames with no points TLV: {self.no_points_tlv}")
        missing = self.missing_points_tlv
        line = f"frames whose header reports points but have no points TLV: {len(missing)}"
        if missing:
            shown = ", ".join(map(str, missing[:10])) + (" ..." if len(missing) > 10 else "")
            line += f" (frame numbers: {shown})"
        out.append(line)
        if self.lab_decode_errors:
            out.append(
                f"lab TLVs that failed to decode: {len(self.lab_decode_errors)} "
                f"(first: {self.lab_decode_errors[0]})"
            )
        return out


def inspect_capture(data: bytes, header_len: int | None = None) -> CaptureFileReport:
    """Analyse raw captured bytes. Doesn't do any I/O.

    Uses ``header_len`` for the stats if given, otherwise the header test's
    verdict, otherwise FRAME_HEADER_LEN.
    """
    header_test = inspect_frames(split_frames(data))
    if header_len is not None:
        used, source = header_len, "--header-len"
    elif header_test.verdict is not None:
        used, source = header_test.verdict, "header test verdict"
    else:
        used, source = FRAME_HEADER_LEN, "default; header test inconclusive"

    report = CaptureFileReport(
        size=len(data), header_test=header_test, header_len=used, header_len_source=source
    )
    stream = FrameStream(header_len=used)
    for frame in stream.feed(data):
        report.frames += 1
        report.parsed.append(frame)
        report.tlv_types.update({t.type for t in frame.tlvs})
        report.points_per_frame.append(len(frame.points))
        if is_lab_frame(frame):
            try:
                report.lab.append(decode_lab(frame))
            except CorruptFrameError as e:
                report.lab_decode_errors.append(f"frame {frame.header.frame_number}: {e}")
        if not has_points_tlv(frame):
            report.no_points_tlv += 1
            if frame.header.num_detected_obj > 0:
                report.missing_points_tlv.append(frame.header.frame_number)
    report.corrupt_frames = stream.corrupt_frames
    report.dropped_bytes = stream.dropped_bytes
    report.length_mismatches = stream.length_mismatches
    return report


# --- point listing --------------------------------------------------------
# Walking test 2026-11-21 (docs/observed_board.md): metres, y = out of the
# board's face, negative velocity = approaching. Which of x/z is left/right vs
# up/down isn't pinned down, so the output labels them only as x, y, z.


def point_range(p: DetectedPoint) -> float:
    """Straight-line distance from the sensor, in the same units as x/y/z."""
    return math.sqrt(p.x * p.x + p.y * p.y + p.z * p.z)


def points_lines(frames: list[Frame], max_frames: int | None = None) -> list[str]:
    """One block per frame listing every point with its range."""
    shown = frames if max_frames is None else frames[:max_frames]
    out = [f"points per frame (showing {len(shown)} of {len(frames)} frames):"]
    for frame in shown:
        out.append(f"frame {frame.header.frame_number}: {len(frame.points)} points")
        if frame.points:
            out.append(f"  {'x':>8} {'y':>8} {'z':>8} {'range':>8} {'velocity':>9}")
            for p in sorted(frame.points, key=point_range):
                out.append(
                    f"  {p.x:8.3f} {p.y:8.3f} {p.z:8.3f} {point_range(p):8.3f} {p.velocity:9.3f}"
                )
    return out


def range_histogram_lines(frames: list[Frame], bin_size: float = 0.5) -> list[str]:
    """Count all points by range, in bins of ``bin_size``, across every frame."""
    ranges = [point_range(p) for f in frames for p in f.points]
    if not ranges:
        return ["range histogram: no points"]
    bins = Counter(int(r // bin_size) for r in ranges)
    most = max(bins.values())
    out = [f"range histogram ({len(ranges)} points from {len(frames)} frames, bin {bin_size:g}):"]
    for b in range(min(bins), max(bins) + 1):
        n = bins.get(b, 0)
        bar = "#" * max(1 if n else 0, round(40 * n / most))
        out.append(f"  {b * bin_size:5.2f}-{(b + 1) * bin_size:5.2f}: {n:6d} {bar}")
    return out
