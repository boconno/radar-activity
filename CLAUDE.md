# CLAUDE.md

Python 3.13 uv project for reading a TI IWR6843AOP radar running TI's
out-of-box demo. See README.md for the frame format and CLI usage.

## Hard rules

- Never open `/dev/ttyUSB*` or any real serial device. That includes running
  `radar send-config` or `radar capture` with a real `--port`. The user runs
  hardware themselves. For local runs, use fakes (`tests/fakes.py`) or
  pyserial's `loop://`.
- Never use sudo.
- Never read anything under `data/`, including captures in `data/raw/`.
  Tests must not write there either. Use `tmp_path` and `--save-dir`.
- Keep TI-provided files (SDK, firmware, TI's `.cfg` files) out of the repo.
- Never write or invent a real radar config. Tests use dummy commands with
  round numbers, and only the fields the code reads are meaningful.
- Stop for review before committing. Show the file tree, verification
  commands and diff.

## Commands

```sh
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run radar send-config some.cfg --dry-run   # safe: opens no port
uv run radar inspect <file.bin>               # offline; reads only that file
```

## Layout

- `src/radar_activity/tlv_parser.py`: frame/TLV parser, `FrameStream`, constants;
  also the lab's compressed points and the total-length fallback
- `src/radar_activity/tracking.py`: vital-signs lab TLVs (targets, presence,
  vital signs), TI-style smoothing, text output (pure, no I/O)
- `src/radar_activity/fake_radar.py`: synthetic frames
- `src/radar_activity/cli_config.py`: .cfg parsing and the CLI send/reply protocol
- `src/radar_activity/duty_cycle.py`: duty-cycle estimate and the 50% check
- `src/radar_activity/capture.py`: capture stats, `--inspect` header-length
  check, and `inspect_capture` (offline analysis; pure function, no I/O)
- `docs/observed_board.md`: real-board observations (the source of truth for the protocol)
- `src/radar_activity/recorder.py`: `radar record`, the always-on recorder
  (probe, configure, hourly files, retention, silence watchdog)
- `src/radar_activity/status.py`: pipeline-monitor status file (counts and
  times only; contract in ~/projects/pipeline-monitor/docs/status-contract.md)
- `src/radar_activity/summary.py`: pipeline-monitor chart totals, per hour: presence
  share and people tracked (never positions or vitals; contract in
  ~/projects/pipeline-monitor/docs/summary-contract.md)
- `src/radar_activity/landing.py`: hourly activity counts for the data platform (one
  JSON line per closed hour) and `radar backfill` from the capture files
- `src/radar_activity/transform.py`: `radar transform`, the daily dbt build of
  `transform/` and the Parquet export (pipeline-monitor name `radar-transform`)
- `transform/`: dbt project: staging over the landing files, contract mart
  `fct_hourly_activity` (see `docs/relationships.md`)
- `deploy/raspberry-pi/`: the `radar-recorder` service, setup/update scripts,
  `radar-inspect` helper, deploy README (Pi steps run by the user)
- `src/radar_activity/cli.py`: the `radar` command. `main(argv, open_port=...)`
  lets tests inject fake ports.

## Joining the platform

This repo is a domain of the personal data platform. System decisions live in
`~/projects/insights/docs/adr/`; use the `data-platform` skill when changing the mart,
its contract or anything published.

- The mart holds counts only. Never add positions, heights, vital signs or target IDs:
  they stay in the raw captures.
- Every mart column carries `meta: {sensitivity: internal|restricted}`; the export
  refuses an untagged one. A contract change also updates
  `insights/contracts/radar/` (`tests/test_platform.py` checks they match).
- Metrics (presence share, people tracked) are defined once in insights' semantic layer,
  not here.
- `uv sync` installs dbt for the tests (the `transform` extra); on the Pi, setup.sh
  installs it with `--extra transform`.

## Observed on the real board

Full record: `docs/observed_board.md`. Update it when the user reports new
observations.

- Success reply: output (if any), then `Done`, then the prompt `mmwDemo:/>`
  with no trailing newline.
- Unknown command: `'<cmd>' is not recognized as a CLI command`, then the
  prompt. There is NO `Done` after an error.
- Echo is likely: typed commands appeared after the prompt
  (`mmwDemo:/>version`) with local echo off. Keep tolerating both.
  `tests/fakes.done_reply` (the default) includes the echo, and
  `no_echo_done_reply` covers the no-echo case.
- `KNOWN_COMMANDS` in `cli_config.py` is this firmware's `help` list. Its
  frame command is `advFrameCfg`, not `advancedFrameCfg`.
- This firmware needs `bpmCfg` for `sensorStart` to succeed. TI's SDK 3.6
  Visualizer config leaves it out. Never edit the original TI cfg in `ti/`;
  make a copy with the change.

## Unverified assumptions (need real data)

- Error markers: `not recognized` and `error` are observed. `invalid usage`
  and `exception` are guesses (`GUESSED_ERROR_MARKERS`).
- Whether the echo is really the board's (likely, not proven).
- Which argument positions hold idleTime and rampEndTime in `profileCfg`.
  The 14/8/7 counts match TI's file, but the positions come from SDK docs.
- All vital-signs lab formats (from TI's docs, not seen on the board yet);
  see "Unverified" in `docs/observed_board.md`.
- The sign of z and of x in the living-room mount (there, z = left/right and
  x = up/down; y = out of the board's face, metres and negative velocity =
  approaching are verified).

## Progress

`docs/progress.md` holds the current status and next steps (currently: the
lab runs and the Pi recorder is deployed; next is the vitals accuracy check).
Hands-on procedures (flashing, replugging, the recorder) are in the
`radar-ops` skill (`.claude/skills/radar-ops/`).
Read it at the start of a session, and update it at the end.

Verified on 2026-11-21 (no longer assumptions): header is 40 bytes, TLV
`length` counts the payload only, and the data port is `if01`.
