"""`radar transform`: the daily dbt build and platform export (run by radar-transform.timer).

1. Build the dbt project in ``transform/`` (staging over the landing files, then the
   contract mart ``fct_hourly_activity``) into the domain's own DuckDB.
2. Export each mart in ``EXPORTS`` as Parquet for the data platform (insights ADR 003):
   only columns tagged ``sensitivity: internal``, ordered by the mart's grain, written to a
   temp name, mode 0640, fsync, rename. Skipped when no export folder is set or it doesn't
   exist yet; once it exists, a failed export fails the run.
3. Report the run to pipeline-monitor as pipeline ``radar-transform`` (daily), with dbt's
   test counts. Names, counts and times only.

No Dagster here, by design (insights ADR 001 allows a documented reason): the recorder is
an always-on collector, and this is one daily step with nothing to schedule around it.
Errors are reported by step and exception class, never by message or value.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from radar_activity.status import Now, StatusFile, utc_now

log = logging.getLogger(__name__)

PIPELINE = "radar-transform"
EXPECTED_INTERVAL_HOURS = 24
DBT_DIR = Path(__file__).resolve().parents[2] / "transform"
EXPORTS = ["fct_hourly_activity"]
TIERS = {"internal", "restricted"}
MAX_FAILED_TESTS = 20


class TransformError(Exception):
    """A step failed; the class name is what gets reported."""


class NoLandingData(TransformError):
    pass


class DbtBuildFailed(TransformError):
    pass


class ExportError(TransformError):
    pass


@dataclass(frozen=True)
class TransformSettings:
    landing_dir: Path
    database: Path
    work_dir: Path  # dbt's target and log folders (the code folder is read-only on the Pi)
    export_dir: Path | None = None
    status_dir: Path | None = None


# --- dbt -------------------------------------------------------------------------------


def dbt_summary(run_results: Path) -> dict:
    """Test counts and the names of failing or warning tests (identifiers only)."""
    counts = {"pass": 0, "warn": 0, "error": 0, "skip": 0}
    failed: list[str] = []
    for r in json.loads(run_results.read_text()).get("results", []):
        uid = r.get("unique_id", "")
        if not uid.startswith("test."):
            continue
        status = {"fail": "error", "error": "error", "runtime error": "error"}.get(
            r.get("status"), r.get("status")
        )
        if status not in counts:
            continue
        counts[status] += 1
        if status in ("warn", "error") and len(failed) < MAX_FAILED_TESTS:
            failed.append(uid.split(".")[2])
    return {**counts, "failed_tests": failed}


def build(settings: TransformSettings) -> tuple[bool, dict | None]:
    """dbt build, quietly. Returns (success, test summary)."""
    from dbt.cli.main import dbtRunner  # slow import; only the transform needs it

    target = settings.work_dir / "target"
    os.environ["RADAR_DUCKDB_PATH"] = str(settings.database)
    os.environ["RADAR_LANDING_DIR"] = str(settings.landing_dir)
    args = [
        "build",
        "--project-dir", str(DBT_DIR),
        "--profiles-dir", str(DBT_DIR),
        "--target-path", str(target),
        "--log-path", str(settings.work_dir / "logs"),
        "--log-level", "none",
    ]  # fmt: skip
    result = dbtRunner().invoke(args)
    results = target / "run_results.json"
    summary = dbt_summary(results) if results.exists() else None
    return bool(result.success), summary


# --- export ----------------------------------------------------------------------------


def _model(manifest: dict, mart: str) -> dict:
    for node in manifest["nodes"].values():
        if node.get("resource_type") == "model" and node["name"] == mart:
            return node
    raise ExportError(f"{mart} isn't in the dbt manifest")


def exportable_columns(manifest: dict, mart: str) -> list[str]:
    """The mart's internal columns in contract order; refuses an untagged column."""
    model = _model(manifest, mart)
    if not model.get("config", {}).get("contract", {}).get("enforced"):
        raise ExportError(f"{mart} has no enforced contract")
    columns = []
    for name, column in model["columns"].items():
        tier = column.get("meta", {}).get("sensitivity")
        if tier not in TIERS:
            raise ExportError(f"{mart}.{name} has no sensitivity tier")
        if tier == "internal":
            columns.append(name)
    return columns


def write_export(conn, manifest: dict, mart: str, directory: Path) -> int:
    """Write one mart; returns its row count."""
    model = _model(manifest, mart)
    columns = ", ".join(exportable_columns(manifest, mart))
    order = ", ".join(model.get("meta", {}).get("grain", [])) or "1"
    relation = f"{model['schema']}.{mart}"
    tmp = directory / f"{mart}.parquet.tmp"
    conn.execute(
        f"copy (select {columns} from {relation} order by {order}) to '{tmp}' (format parquet)"
    )
    fd = os.open(tmp, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o640)  # the service runs with UMask=0077; the platform group reads it
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, directory / f"{mart}.parquet")
    (rows,) = conn.execute(f"select count(*) from {relation}").fetchall()[0]
    return int(rows)


def export(settings: TransformSettings) -> int | None:
    """Export the marts; returns the rows exported, or None when there's no export folder."""
    import duckdb

    manifest = json.loads((settings.work_dir / "target" / "manifest.json").read_text())
    directory = settings.export_dir
    # Not read_only: dbt still holds this file open in this process, and DuckDB refuses a
    # second connection with a different configuration. Only selects and COPY TO run here.
    conn = duckdb.connect(str(settings.database))
    try:
        if directory is None or not directory.is_dir():
            log.info("no platform export folder: nothing exported")
            (rows,) = conn.execute(
                f"select count(*) from {_model(manifest, EXPORTS[0])['schema']}.{EXPORTS[0]}"
            ).fetchall()[0]
            return int(rows)
        return sum(write_export(conn, manifest, mart, directory) for mart in EXPORTS)
    finally:
        conn.close()


# --- the run ---------------------------------------------------------------------------


def run(settings: TransformSettings, now: Now = utc_now) -> int:
    """One transform run, reported to pipeline-monitor. Returns the exit status."""
    status = StatusFile(
        settings.status_dir,
        now,
        pipeline=PIPELINE,
        expected_interval_hours=EXPECTED_INTERVAL_HOURS,
    )
    status.start_run(now())
    step, dbt = "landing", None
    try:
        if not any(settings.landing_dir.glob("hours-*.jsonl")):
            raise NoLandingData("no landing files yet")
        settings.work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        step = "dbt_build"
        ok, dbt = build(settings)
        if not ok:
            raise DbtBuildFailed("dbt build failed")
        step = "platform_export"
        rows = export(settings)
    except Exception as e:
        log.error("transform failed at %s (%s)", step, type(e).__name__)
        status.finish_run(now(), "failure", 0, step, type(e).__name__, dbt)
        return 1
    log.info("transform done: %d hours in the mart", rows or 0)
    status.finish_run(now(), "success", rows or 0, dbt=dbt)
    return 0
