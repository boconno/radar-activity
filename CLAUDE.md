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
```

## Layout

- `src/radar_activity/tlv_parser.py`: frame/TLV parser, `FrameStream`, constants
- `src/radar_activity/fake_radar.py`: synthetic frames
- `src/radar_activity/cli_config.py`: .cfg parsing and the CLI send/reply protocol
- `src/radar_activity/duty_cycle.py`: duty-cycle estimate and the 50% check
- `src/radar_activity/capture.py`: capture stats and `--inspect` header-length check
- `src/radar_activity/cli.py`: the `radar` command. `main(argv, open_port=...)`
  lets tests inject fake ports.

## Unverified assumptions (need real data)

- `FRAME_HEADER_LEN = 40`. TI docs say 44. `radar capture --inspect` checks this.
- TLV `length` counts the payload only, not the 8-byte TLV header (SDK 3.x).
- The CLI replies `Done` on success. The error markers are listed in
  `cli_config.ERROR_MARKERS`.
- Argument positions in `profileCfg`, `chirpCfg` and `frameCfg` follow SDK 3.x.
