"""Status file for pipeline-monitor (~/projects/pipeline-monitor, docs/status-contract.md).

The recorder runs continuously; each hour of recording counts as one "run". The file holds
names, counts and times only: the run's start and end, success or failure, the failing
step and exception class name, and how many frames were recorded. Never radar data,
positions or vital signs.

Written only when a status folder is given (RADAR_STATUS_DIR on the Pi). Errors are
logged by type and never raised: a broken status folder must not stop the recording.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
PIPELINE = "radar"
EXPECTED_INTERVAL_HOURS = 1  # one run per hour; the monitor calls it stale after 3 h
MAX_RUNS = 30
FILE_NAME = "status.json"

Now = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


class StatusFile:
    """Keeps the last MAX_RUNS runs (newest first) and rewrites the file on each change."""

    def __init__(
        self,
        directory: Path | None,
        now: Now = utc_now,
        *,
        pipeline: str = PIPELINE,
        expected_interval_hours: int = EXPECTED_INTERVAL_HOURS,
    ):
        self.directory = directory
        self.now = now
        self.pipeline = pipeline
        self.expected_interval_hours = expected_interval_hours
        self.runs: list[dict[str, Any]] = []
        if directory is not None:
            self._load()

    @property
    def path(self) -> Path | None:
        return None if self.directory is None else self.directory / FILE_NAME

    def _load(self) -> None:
        """Keep earlier runs across restarts. A run left 'running' by a crash is closed."""
        try:
            doc = json.loads(self.path.read_text())  # type: ignore[union-attr]
            runs = [r for r in doc["runs"] if isinstance(r, dict)][:MAX_RUNS]
        except FileNotFoundError:
            return
        except Exception as e:
            log.warning("ignoring the previous status file (%s)", type(e).__name__)
            return
        for run in runs:
            if run.get("status") == "running":
                run["status"] = "canceled"
                run["finished_at"] = doc.get("updated_at") or run["started_at"]
        self.runs = runs

    def start_run(self, started_at: datetime) -> None:
        # The contract needs runs newest first. The Pi has no battery-backed clock, so right
        # after boot the time can be behind the last run: never start before it.
        start = iso(started_at)
        if self.runs and start < self.runs[0]["started_at"]:
            start = self.runs[0]["started_at"]
        self.runs.insert(
            0,
            {
                "started_at": start,
                "finished_at": None,
                "status": "running",
                "trigger": "schedule",
                "failed_step": None,
                "error_type": None,
                "rows_synced": 0,
            },
        )
        del self.runs[MAX_RUNS:]
        self.write()

    def update_running(self, frames: int) -> None:
        if self.runs and self.runs[0]["status"] == "running":
            self.runs[0]["rows_synced"] = frames

    def finish_run(
        self,
        finished_at: datetime,
        status: str,
        frames: int,
        failed_step: str | None = None,
        error_type: str | None = None,
        dbt: dict[str, Any] | None = None,
    ) -> None:
        if not self.runs or self.runs[0]["status"] != "running":
            return
        if dbt is not None:
            self.runs[0]["dbt"] = dbt
        self.runs[0].update(
            finished_at=max(iso(finished_at), self.runs[0]["started_at"]),
            status=status,
            failed_step=failed_step,
            error_type=error_type,
            rows_synced=frames,
        )
        self.write()

    def document(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "pipeline": self.pipeline,
            "updated_at": iso(self.now()),
            "expected_interval_hours": self.expected_interval_hours,
            "runs": self.runs,
        }

    def write(self) -> None:
        if self.directory is None:
            return
        try:
            write_atomic(self.directory, json.dumps(self.document(), indent=2) + "\n")
        except Exception as e:
            log.warning("couldn't write the pipeline-monitor status file (%s)", type(e).__name__)


def write_atomic(directory: Path, text: str) -> None:
    """Temp file in the same folder, mode 0640, fsync, then rename over status.json."""
    tmp = directory / (FILE_NAME + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    try:
        os.fchmod(fd, 0o640)  # the service runs with UMask=0077
        view = memoryview(text.encode())
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, directory / FILE_NAME)
