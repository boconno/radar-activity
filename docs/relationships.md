# Joining radar-activity to other sources

This repository never joins its data to another source in dbt. It publishes one
**contract mart** with a documented grain and keys; the data platform
([insights](https://github.com/boconno/insights)) joins sources at query time. The same
facts are in machine-readable form in the mart's `meta` block
(`transform/models/marts/_marts__models.yml`).

## The contract mart

| Mart | Grain | Notes |
|---|---|---|
| `marts.fct_hourly_activity` | `hour_start_utc` | One row per recorded hour. Sparse: an hour with no recording has no row |

Columns are counts only: frames recorded and decoded, frames with someone inside the
presence box, and people tracked summed over frames. Shares and averages are formed
downstream from the sums, so they stay correct over any period:

- presence share = `present_frames / presence_frames`
- people tracked (average) = `target_frames / lab_frames`

Never positions, heights, vital signs or target IDs: those stay in the raw captures on the
Pi (30-day retention) and never leave the recorder's private folder. Every column is
tagged `meta.sensitivity: internal`. The mart is exported as Parquet after each daily
build (`src/radar_activity/transform.py`, insights ADRs 003 and 008).

## Time

- `hour_start_utc` is the hour the recorder's file covers, in UTC. It's the grain because
  local hours repeat on the night the clocks go back.
- `hour_start_local`, `activity_date` and `local_hour` are the same hour in local time
  (dbt var `local_timezone`). `activity_date` uses the same day boundary as amex's
  `spend_date`, so the two join on the local calendar date.

## Joining with other domains

| With | Join | Caveats |
|---|---|---|
| amex (`fct_daily_spend_by_category`) | `activity_date = spend_date` | Card times are often placeholders, so join by day, not hour |
| WHOOP (sleep, recovery) | `activity_date` with the night's or day's date | Decide which date a night belongs to in the cross-domain model (insights step 11) |
| TV watch log (planned) | local hour | Presence in the room while something is playing |

## Where the data comes from

1. The recorder (`radar record`, always on) decodes every frame and, when an hour closes,
   appends that hour's counts as one JSON line to `RADAR_LANDING_DIR/hours-YYYY-MM.jsonl`
   (`src/radar_activity/landing.py`). A restart can close the same hour twice; staging
   sums them.
2. `radar backfill` lands past hours from the capture files still on disk (once, at
   deploy; safe to run again).
3. `radar-transform.timer` runs `radar transform` daily at 04:15: dbt build into the
   domain's own DuckDB, then the Parquet export.

No Dagster: the recorder is an always-on collector, and the transform is a single daily
step with nothing to orchestrate around it (insights ADR 001 allows a documented reason).
