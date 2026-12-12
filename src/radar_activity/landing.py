"""Hourly activity counts for the data platform: the raw layer the dbt models read.

When the recorder closes an hour, one JSON line of that hour's counts is appended to
``hours-YYYY-MM.jsonl`` (UTC month) in the landing folder. The counts are additive, so
dbt can sum them over any period and form the shares itself:

- ``frames``: frames recorded; ``lab_frames``: frames the vital-signs lab decoded
- ``presence_frames``: lab frames carrying a presence flag; ``present_frames``: of those,
  the ones with someone inside the presence box
- ``target_frames``: people tracked, summed over lab frames (an average needs / lab_frames)
- ``skipped_frames``: lab frames that didn't decode

Counts only: never positions, heights, vital signs or target IDs. Written only when a
landing folder is given (RADAR_LANDING_DIR on the Pi), inside the service's private data
folder. A restart can close the same hour twice; the dbt staging model sums rows per hour.
Errors are logged by type and never raised: the recording comes first.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

from radar_activity.summary import HourActivity

log = logging.getLogger(__name__)

FIELDS = (
    "frames",
    "lab_frames",
    "presence_frames",
    "present_frames",
    "target_frames",
    "skipped_frames",
)


def hour_row(hour_start: datetime, frames: int, activity: HourActivity) -> dict:
    return {
        "hour_start": hour_start.astimezone(UTC)
        .replace(minute=0, second=0, microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "frames": frames,
        "lab_frames": activity.lab_frames,
        "presence_frames": activity.presence_known,
        "present_frames": activity.presence_on,
        "target_frames": activity.targets,
        "skipped_frames": activity.skipped,
    }


def file_for(directory: Path, hour_start: datetime) -> Path:
    return directory / f"hours-{hour_start.astimezone(UTC):%Y-%m}.jsonl"


def append_hour(directory: Path | None, hour_start: datetime, frames: int, activity) -> None:
    """Append one hour's counts (owner-only file, fsync'd). Never raises."""
    if directory is None:
        return
    try:
        line = json.dumps(hour_row(hour_start, frames, activity), separators=(",", ":")) + "\n"
        fd = os.open(file_for(directory, hour_start), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode())
            os.fsync(fd)
        finally:
            os.close(fd)
    except Exception as e:
        log.warning("couldn't write the hour's activity counts (%s)", type(e).__name__)


def landed_hours(directory: Path) -> set[str]:
    """The hours already in the landing files (for backfill: never land an hour twice)."""
    hours: set[str] = set()
    for path in sorted(directory.glob("hours-*.jsonl")):
        for line in path.read_text().splitlines():
            try:
                hours.add(json.loads(line)["hour_start"])
            except (ValueError, KeyError, TypeError):
                continue
    return hours


CHUNK = 1 << 20


def backfill(raw_dir: Path, landing_dir: Path, now: datetime) -> tuple[int, int]:
    """Land the counts of past hours from the recorder's hourly capture files.

    Skips the current hour (still being written) and any hour already landed, so it's
    safe to run again. Reads the captures (which hold vital signs) only to count frames;
    nothing but the counts is written. Returns (hours landed, hours skipped).
    """
    from radar_activity.recorder import FILE_RE, HOUR_FORMAT
    from radar_activity.tlv_parser import FrameStream

    landing_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    done = landed_hours(landing_dir)
    current = now.astimezone(UTC).strftime(HOUR_FORMAT)
    landed = skipped = 0
    for path in sorted(raw_dir.iterdir()):
        m = FILE_RE.match(path.name)
        if not m:
            continue
        start = datetime.strptime(m.group(1), HOUR_FORMAT).replace(tzinfo=UTC)
        key = hour_row(start, 0, HourActivity())["hour_start"]
        if m.group(1) >= current or key in done:
            skipped += 1
            continue
        stream, activity, frames = FrameStream(), HourActivity(), 0
        with path.open("rb") as f:
            while chunk := f.read(CHUNK):
                found = stream.feed(chunk)
                frames += len(found)
                activity.observe(found)
        append_hour(landing_dir, start, frames, activity)
        landed += 1
    return landed, skipped
