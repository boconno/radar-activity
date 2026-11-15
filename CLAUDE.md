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

- `src/radar_activity/tlv_parser.py`: frame/TLV parser, `FrameStream`, constants
- `src/radar_activity/fake_radar.py`: synthetic frames
- `src/radar_activity/cli_config.py`: .cfg parsing and the CLI send/reply protocol
- `src/radar_activity/duty_cycle.py`: duty-cycle estimate and the 50% check
- `src/radar_activity/capture.py`: capture stats, `--inspect` header-length
  check, and `inspect_capture` (offline analysis; pure function, no I/O)
- `docs/observed_board.md`: real-board observations (the source of truth for the protocol)
- `src/radar_activity/cli.py`: the `radar` command. `main(argv, open_port=...)`
  lets tests inject fake ports.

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

## Unverified assumptions (need real data)

- `FRAME_HEADER_LEN = 40`. TI docs say 44. `radar capture --inspect` checks this.
- TLV `length` counts the payload only, not the 8-byte TLV header (SDK 3.x).
- Error markers: only `not recognized` is observed (`OBSERVED_ERROR_MARKERS`).
  `error`, `invalid usage` and `exception` are guesses (`GUESSED_ERROR_MARKERS`).
- Whether the echo is really the board's (likely, not proven).
- Argument positions in `profileCfg`, `chirpCfg` and `frameCfg` follow SDK 3.x.
