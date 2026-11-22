# Progress and next steps

Where the project stands, so work can pick up after a break. Board
observations live in [observed_board.md](observed_board.md); this file is the
to-do list. Update both at the end of each session.

## Status (2026-11-22)

**Done**

- Parser, fake radar, tests, lint (`uv run pytest`, `uv run ruff check .`).
- Config sender with duty-cycle check; capture tool; offline `radar inspect`
  with `--points`.
- Real board running TI's out-of-box (OOB) demo from a Raspberry Pi 5:
  40-byte header and TLV format verified, ports identified, `bpmCfg` fix found.
- Walking tests: metres, y = out of the board's face, negative velocity =
  approaching. In the living-room mount, z = left/right and x = up/down.
- Sensor placed in the living room; empty-room baseline recorded.

**Found the hard way**

- A person sitting still about 0.5-1 m beside the board, below it, was **not
  detected**. The OOB demo only outputs raw points and the seat was at the
  edge of the field of view. Detecting a seated person there is a must.

## Next steps

1. **Build a stable mount** for the board: 1-1.5 m high, 0-15° down tilt,
   the seat 2-4 m in front, nothing metal in front of the antenna face, the
   same edge up as now. Mark the top edge.
2. **Check the board revision.** TI's Vital Signs With People Tracking lab
   needs IWR6843AOP ES2.0 (confirmed) on EVM **Rev F or later** (not checked).
3. **Get TI's Radar Toolbox**: the lab's prebuilt binary and
   `vital_signs_AOP_xm.cfg` go in the git-ignored `ti/` folder.
4. **Paste TI's "Understanding UART Data Output" page** into the chat: it has
   the frame header and the TLV type numbers the lab page leaves out.
5. **Code (Claude, offline):** decoders for the lab's TLVs (compressed point
   cloud, target list, target index, presence, vital signs), fake-radar
   frames, tests. Keep the OOB parser working.
6. **Flash the lab firmware** with UniFlash (board in flashing mode). The OOB
   demo can be flashed back later.
7. **Bring-up, same as for the OOB demo:** `send-config --dry-run`, send,
   `capture --inspect`, then an empty-room baseline and a seated test.

Open questions: see "Unverified" in [observed_board.md](observed_board.md).

## People-tracking lab: notes from TI's user guide

- Tracks moving people and keeps tracking them when they sit or lie still.
  Outputs a target list (ID, x/y/z position, velocity, acceleration), a
  target index per point, a presence flag, and vital signs.
- Static tracks are only allowed inside `staticBoundaryBox`; TI recommends its
  NearY be at least 2 m, hence the seat 2-4 m from the board.
- `sensorPosition` (height, azimuth tilt, elevation tilt) makes coordinates
  world coordinates, so z becomes height.
- Chirp: max range 7.2 m, max radial velocity 8.38 m/s, range resolution
  0.084 m, 90 ms frames.
- The device must be restarted before sending a new configuration.
- Vital signs are only meaningful after 20 s or more of stillness, facing the
  chest, within 5 m. Treat them as rough; they are health data, so they stay in
  `data/`.

## Resuming

On the Pi, in `~/radar-activity` (get there from the Mac with
`ssh <user>@<pi>.local`):

```sh
CLI=/dev/serial/by-id/usb-Silicon_Labs_CP2105_..._-if00-port0   # full name: ls /dev/serial/by-id/
DATA=/dev/serial/by-id/usb-Silicon_Labs_CP2105_..._-if01-port0
uv run radar send-config ti/<cfg>_bpm.cfg --port "$CLI"
uv run radar capture --port "$DATA" --duration 10 --save
uv run radar send-config stop.cfg --port "$CLI"
uv run radar inspect "$(ls -t data/raw/*.bin | head -1)" --points --max-frames 5
```

Code changes are made on the Mac and copied to the Pi with `rsync` (run on the
Mac).
