# radar-activity

Python tools for a small mmWave radar sensor (Texas Instruments IWR6843AOP) that detects
whether people are in a room, where they are, and roughly their heart and breathing
rates, all without a camera. A Raspberry Pi records the radar around the clock, and the
hourly totals ("someone was present 40% of this hour") feed my
[pipeline-monitor](https://github.com/boconno/pipeline-monitor) dashboard.

The radar streams binary frames over USB. Much of this project is working out that
format from TI's docs and checking it against the real board, where the docs turned out
to be wrong in places (see [Checked against the real board](#checked-against-the-real-board)).
Everything is tested against a fake radar, so the tests need no hardware.

**Built with:** Python, uv, pyserial, pytest, systemd.

It works with TI's out-of-box (OOB) demo firmware or TI's Vital Signs With People
Tracking lab, and includes:

- a parser for the UART output frames of both
- decoders for the lab's tracked people, presence flag and vital signs
- a config sender for the CLI port, with a duty-cycle safety check
- a capture tool for the data port
- a fake radar that produces synthetic frames for tests

Nothing opens a serial port unless you pass `--port` explicitly. There is no
default device path.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13.

```sh
uv sync                    # create .venv, install dev tools
uv run pytest              # run tests
uv run ruff check .        # lint
uv run ruff format --check .
uv run pre-commit install  # gitleaks and lint on every commit
```

## Layout

```
src/radar_activity/
  tlv_parser.py   # frame/TLV parser and FrameStream (resyncing byte-stream reader)
  tracking.py     # vital-signs lab TLVs: targets, presence, vital signs (no I/O)
  fake_radar.py   # synthetic frame builder and FakeRadar generator
  cli_config.py   # .cfg parsing and the CLI-port command/reply protocol
  duty_cycle.py   # transmit duty-cycle ESTIMATE from profileCfg/chirpCfg/frameCfg
  capture.py      # data-port capture stats and header-length inspection
  recorder.py     # `radar record`: always-on recorder (hourly files, retention)
  status.py       # pipeline-monitor status file (counts and times only)
  summary.py      # pipeline-monitor chart totals: hourly presence share, people tracked
  cli.py          # the `radar` command
docs/
  observed_board.md  # what has actually been seen on the real board
tests/
  fakes.py        # fake CLI/data ports and a fake clock (no real devices)
  test_*.py
```

## Usage

The IWR6843AOP enumerates as two serial ports: the CLI (config) port at
115200 baud and the data port at 921600 baud. Check which one is which on your
machine before you pass them in.

### Sending a config

```sh
uv run radar send-config my.cfg --dry-run          # print what would be sent; no port opened
uv run radar send-config my.cfg --port <CLI port>  # send it
```

- Lines starting with `%` are comments. Blank lines are skipped.
- After each command, the sender waits for `Done` or an error line, for up to
  `--timeout` seconds (default 2). It stops at the first error or timeout and
  exits with status 1.
- A warning is printed for any command whose name isn't in `KNOWN_COMMANDS`,
  the 37 names this firmware's `help` lists. This also happens on
  `--dry-run`. It's a warning only; the command is still sent.
- `--terminator` sets the line ending. The default is `\n`. Escapes are
  accepted, e.g. `--terminator '\r\n'`.
- Lines containing `not recognized` or `error` (both observed on the board),
  or `invalid usage` or `exception` (guesses, not yet observed), count as errors.
  Matching is case-insensitive. Other lines before `Done`, such as
  `Ignored: Sensor is already stopped`, are printed but don't stop the run.

**Duty-cycle check.** This runs before anything is sent, including on
`--dry-run`. It is an estimate, not a regulatory or thermal calculation:

```
duty ~= numLoops * sum over the frame's chirps of (idleTime + idleTimeVar + rampEndTime)
        / framePeriodicity
```

- Idle time is counted as active, so the estimate errs high. A ramp-only
  figure is printed alongside it.
- TX antenna count and output power are ignored.
- Above 50%, the sender refuses with exit status 2 unless you pass `--force`.
- It also refuses if it can't estimate: `advFrameCfg`/`subFrameCfg`,
  `contModeCfg` (continuous-wave mode, which the frame formula can't bound), a missing
  `frameCfg`, chirp indices no `chirpCfg` covers, or argument counts that
  don't match the SDK 3.x CLI (`profileCfg` 14, `chirpCfg` 8, `frameCfg` 7).
- A cfg with none of those commands (e.g. just `sensorStop`) passes.

**This firmware needs `bpmCfg` in the cfg.** Without it, `sensorStart`
fails with `Error: Full configuration must be provided before sensor can be
started the first time`. The SDK 3.6 Visualizer leaves it out, so add
`bpmCfg -1 0 0 1` (BPM disabled) before `sensorStart`. After a failed start,
power-cycle the board before sending the config again.

### Capturing

```sh
uv run radar capture --port <data port>                 # frames/s and points/s, Ctrl-C to stop
uv run radar capture --port <data port> --duration 30 --save
uv run radar capture --port <data port> --inspect       # check header length 40 vs 44
```

- `--save` writes raw bytes to `data/raw/capture-YYYYmmdd-HHMMSS.bin`. Use
  `--save-dir` to write somewhere else.
- **Frames with no points TLV** are counted. A frame with no detections
  legitimately has no type-1 TLV. A frame whose header reports
  `num_detected_obj > 0` but has no points TLV is counted separately, and the
  first one prints a warning. That usually means point output is disabled in
  the cfg.
- `--inspect` collects the first `--inspect-frames` frames (default 10). Each
  one is cut out using `total_packet_len`, which sits at a fixed offset
  either way, and parsed with header length 40 and with 44.
  - A length counts as clean if the frame parses, no TLV has type 0, the
    point count matches, and fewer than 32 bytes are left after the TLVs.
  - Frames with no TLVs fit either length, so they're excluded from the
    verdict.
  - The exit status is 0 only if exactly one length parses every frame that
    has TLVs.

### Inspecting a saved capture offline

```sh
uv run radar inspect data/raw/capture-20261115-120000.bin
uv run radar inspect <file.bin> --header-len 44     # force the length used for stats
uv run radar inspect <file.bin> --points           # list points per frame + range histogram
uv run radar inspect <file.bin> --targets          # lab: tracked people per frame
uv run radar inspect <file.bin> --vitals           # lab: heart/breathing rates (health data)
```

This reads only the file you name. It doesn't need the radar, and it opens no
port. It reports:

- the 40 vs 44 header-length test, as in `capture --inspect`, run on every frame in the file
- which TLV types appear, and in how many frames
- points per frame: min, mean, max, and how many frames had 0 points
- frames with no points TLV, and the frame numbers of frames whose header
  reports `num_detected_obj > 0` but have no points TLV
- for a vital-signs lab capture: counts of frames with tracked people,
  presence flags and vital-signs packets (counts only, no values)

`--vitals` prints one line per vital-signs packet with the heart rate (median
of the last 10, as TI's visualizer shows it) and breathing rate. These are
rough estimates and health data: keep them in your terminal.

The stats use `--header-len` if you give it. Otherwise they use the header
test's verdict, or 40 if the test is inconclusive. The exit status is 0 only
when the header test reaches a verdict.

### Recording around the clock (Pi service)

```sh
uv run radar record --cfg radar.cfg --dir data/raw --duration 60   # a short manual run
```

`radar record` finds the radar's ports by USB id, sends the config only if the radar
isn't already streaming, and writes `capture-YYYYMMDDTHHZ.bin` per UTC hour, deleting
files older than `--retention-days` (30). On the Pi it runs as the `radar-recorder`
service: see [deploy/raspberry-pi/README.md](deploy/raspberry-pi/README.md).

## CLI reply format (observed)

Details are in [docs/observed_board.md](docs/observed_board.md).

- **Success:** the command's output (if any), then `Done`, then the prompt
  `mmwDemo:/>` with no trailing newline.
- **Unknown command:** `'<cmd>' is not recognized as a CLI command`, then the
  prompt. There is **no** `Done` after an error.
- **Echo:** the board probably echoes typed commands. They appeared right
  after the prompt (`mmwDemo:/>version`) with local echo off in the terminal.
  The sender tolerates replies with or without the echo.

## Frame format

All integers are little-endian.

| Offset | Size | Field |
|---|---|---|
| 0  | 8 | magic word `02 01 04 03 06 05 08 07` |
| 8  | 4 | version |
| 12 | 4 | total_packet_len (whole frame, including header and padding) |
| 16 | 4 | platform |
| 20 | 4 | frame_number |
| 24 | 4 | time_cpu_cycles |
| 28 | 4 | num_detected_obj |
| 32 | 4 | num_tlvs |
| 36 | 4 | sub_frame_number |
| 40 | … | TLVs: `uint32 type`, `uint32 length` (payload bytes), payload |

Supported TLV: **type 1, detected points**. Each point is 16 bytes: four
float32s, x, y, z (m) and velocity (m/s). Other TLV types are kept as raw
`Tlv(type, payload)` entries in `Frame.tlvs`.

The vital-signs lab uses the same header and TLV header, with these TLVs
(from TI's docs; not yet seen on the board, details in `tracking.py`):

| Type | Content |
|---|---|
| 1010 | target list: 112 bytes per tracked person, x/y/z (observed: z is relative to the sensor height, not the floor) |
| 1011 | target index: track ID per point of the previous frame |
| 1012 | target height (max/min z), if sent |
| 1020 | compressed point cloud, decoded into `Frame.points` (sensor x/y/z) |
| 1021 | presence flag |
| 1040 | vital signs: 136 bytes, heart and breathing rates and waveforms |

TI's own parser skips its total-length check for this lab. If a frame's TLVs
run past `total_packet_len`, `FrameStream` walks the TLVs instead (never past
the next magic word) and counts it as a length mismatch.

### Checked against the real board

These were checked on 2026-11-21 on the IWR6843AOP with SDK 3.6.2. Details
are in [docs/observed_board.md](docs/observed_board.md).

1. **Header size: `FRAME_HEADER_LEN = 40`** (in `tlv_parser.py`, magic word
   included). TI's docs say 44 bytes, but real frames parse at 40 and fail at 44.
2. **TLV `length` counts only the payload**, not the 8-byte TLV header.
3. **The point count in TLV 1 matches `num_detected_obj`.** This held on every
   real frame so far. A mismatch raises `CorruptFrameError`.
4. **Point coordinates are in metres, and y points straight out of the board's
   face. Negative velocity means approaching.** This was checked with a walking
   test. Which of x and z is horizontal depends on how the board is turned.

### Verifying the header size

The quickest check is `radar capture --port <data port> --inspect` (see
above). To check by hand, use the `header_len=` override that every parse
function takes, so you can compare both
values on one real frame without editing code:

```python
from radar_activity.tlv_parser import parse_frame, FrameStream

raw = ...  # bytes of one captured frame, starting at the magic word
for n in (40, 44):
    try:
        f = parse_frame(raw, header_len=n)
        print(n, [t.type for t in f.tlvs], len(f.points), f.header.num_detected_obj)
    except Exception as e:
        print(n, "->", type(e).__name__, e)
```

The right value gives a first TLV type of `1` (when objects were detected), a
point count equal to `num_detected_obj`, and sensible coordinates. The wrong
value shifts every TLV by 4 bytes. That usually shows up as a type-0 TLV or a
`CorruptFrameError`. If 44 is right, any bytes after the 40 known ones appear
in `FrameHeader.extra`. In that case, change `FRAME_HEADER_LEN` and the test
that pins it.

## Errors

- `TruncatedFrameError`: the buffer ends before the frame does. More bytes may fix it.
- `BadMagicError`: the buffer doesn't start with the magic word.
- `CorruptFrameError`: the frame is complete but inconsistent (bad lengths, counts).

`FrameStream.feed(chunk)` accepts arbitrary chunks. It returns complete frames,
skips garbage and corrupt frames by resyncing on the next magic word, and
counts `dropped_bytes` and `corrupt_frames`.

## Not included

TI-provided files (SDK, firmware binaries, chirp `.cfg` files) are deliberately
kept out of the repo for now. `.gitignore` excludes `/ti/`, `/vendor/` and
`*.bin`. `data/` is also ignored.
