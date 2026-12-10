"""Hourly activity totals for pipeline-monitor's charts (its docs/summary-contract.md).

While recording, the recorder hands every decoded frame of the hour to ``HourActivity``.
When the hour closes, two numbers per hour go into ``summary.json``:

- ``presence_share``: the percent of the hour's frames with the lab's presence flag set
  (someone inside ``presenceBoundaryBox``).
- ``people_tracked``: the average number of people (targets) the radar was tracking.

Totals per hour only: never positions, heights, vital signs, target IDs or raw data. The
file keeps the last ``KEEP_DAYS`` days, like the capture files. It stays on the Pi;
pipeline-monitor's Mac app fetches it over a locked key and keeps it in memory only.

Written only when a summary folder is given (RADAR_SUMMARY_DIR on the Pi). Errors are
logged by type and never raised: a broken summary folder must not stop the recording.
"""

from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from radar_activity.status import Now, iso, utc_now
from radar_activity.tlv_parser import Frame
from radar_activity.tracking import decode_lab, is_lab_frame

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
PIPELINE = "radar"
FILE_NAME = "summary.json"
KEEP_DAYS = 30
PRESENCE = "presence_share"
PEOPLE = "people_tracked"
SERIES = {PRESENCE: "percent", PEOPLE: "count"}


@dataclass
class HourActivity:
    """Counts for one hour of frames. Holds counts only, never a frame's contents."""

    lab_frames: int = 0
    presence_known: int = 0
    presence_on: int = 0
    targets: int = 0
    skipped: int = 0  # frames that didn't decode

    def observe(self, frames: Iterable[Frame]) -> None:
        for frame in frames:
            try:
                if not is_lab_frame(frame):
                    continue
                out = decode_lab(frame)
            except Exception:
                self.skipped += 1
                continue
            self.lab_frames += 1
            self.targets += len(out.targets)
            if out.presence is not None:
                self.presence_known += 1
                self.presence_on += out.presence

    def values(self) -> dict[str, float]:
        """The hour's chart values; a series is left out when there's nothing to base it on."""
        values = {}
        if self.presence_known:
            values[PRESENCE] = round(100 * self.presence_on / self.presence_known, 1)
        if self.lab_frames:
            values[PEOPLE] = round(self.targets / self.lab_frames, 2)
        return values


def hour_start(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


class SummaryFile:
    """Keeps the last KEEP_DAYS days of hourly points and rewrites the file each hour."""

    def __init__(self, directory: Path | None, now: Now = utc_now):
        self.directory = directory
        self.now = now
        self.points: dict[str, dict[str, float]] = {name: {} for name in SERIES}
        if directory is not None:
            self._load()

    @property
    def path(self) -> Path | None:
        return None if self.directory is None else self.directory / FILE_NAME

    def _load(self) -> None:
        """Keep earlier hours across restarts; anything unexpected is dropped."""
        try:
            doc = json.loads(self.path.read_text())  # type: ignore[union-attr]
            for series in doc["series"]:
                kept = self.points.get(series["name"])
                if kept is None:
                    continue
                for t, _key, value in series["points"]:
                    datetime.fromisoformat(t)
                    if isinstance(value, int | float) and math.isfinite(value):
                        kept[t] = float(value)
        except FileNotFoundError:
            return
        except Exception as e:
            log.warning("ignoring the previous summary file (%s)", type(e).__name__)
            self.points = {name: {} for name in SERIES}

    def add_hour(self, started_at: datetime, activity: HourActivity) -> None:
        """Record one hour (replacing an earlier entry for the same hour), then write."""
        values = activity.values()
        if not values:
            return
        t = iso(hour_start(started_at))
        for name, value in values.items():
            self.points[name][t] = value
        cutoff = iso(hour_start(self.now()) - timedelta(days=KEEP_DAYS))
        for kept in self.points.values():
            for old in [k for k in kept if k < cutoff]:  # same-format UTC keys sort by time
                del kept[old]
        self.write()

    def document(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "pipeline": PIPELINE,
            "updated_at": iso(self.now()),
            "series": [
                {
                    "name": name,
                    "grain": "hour",
                    "unit": unit,
                    "points": [[t, None, v] for t, v in sorted(self.points[name].items())],
                }
                for name, unit in SERIES.items()
            ],
        }

    def write(self) -> None:
        if self.directory is None:
            return
        try:
            write_atomic(self.directory, json.dumps(self.document(), separators=(",", ":")))
        except Exception as e:
            log.warning("couldn't write the pipeline-monitor summary file (%s)", type(e).__name__)


def write_atomic(directory: Path, text: str) -> None:
    """Temp file in the same folder, mode 0640, fsync, then rename over summary.json."""
    tmp = directory / (FILE_NAME + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
    try:
        os.fchmod(fd, 0o640)  # the service runs with UMask=0077
        view = memoryview(text.encode())
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, directory / FILE_NAME)
