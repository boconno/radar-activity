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

**Data platform (built 2026-12-12, not deployed)**

- The recorder lands each hour's activity counts (`landing.py`); `radar backfill` lands
  past hours from the captures; `radar-transform.timer` builds the dbt mart
  `fct_hourly_activity` daily at 04:15 and exports it as Parquet for the platform
  (`docs/relationships.md`). Deploy steps: `deploy/raspberry-pi/README.md`, step 5,
  together with insights' radar metrics (its plan step 9).

## Next steps

1. **Build a stable mount** for the board: 1-1.5 m high, 0-15° down tilt,
   the seat 2-4 m in front, nothing metal in front of the antenna face, the
   same edge up as now. Mark the top edge.
   *2026-12-06:* board placed on a plank on the tank lid under the TV, facing
   the couch: 40 in (1.02 m) high, level, 6 ft (1.83 m) from the couch.
   Height is fine; the distance is just under the 2 m NearY TI recommends
   (see below). Still to do: confirm the distance to a seated chest, confirm
   the radar chip faces the couch, fix the plank and board in place.
2. **Check the board revision.** TI's Vital Signs With People Tracking lab
   needs IWR6843AOP ES2.0 (confirmed) on EVM **Rev F or later**.
   *Done 2026-12-06:* EVM is **Rev G** (printed on the front, the radar-chip
   side). The back has the ICBOOST/DCA connectors and no revision.
3. **Get TI's Radar Toolbox**: the lab's prebuilt binary and
   `vital_signs_AOP_xm.cfg` go in the git-ignored `ti/` folder.
   *2026-12-06:* downloaded Radar Toolbox 4.30.00.06 to the Mac's
   `~/Downloads/radar_toolbox_4_30_00_06`. The lab is in
   `source/ti/examples/Industrial_and_Personal_Electronics/Vital_Signs/Vital_Signs_With_People_Tracking/`:
   `prebuilt_binaries/vital_signs_tracking_6843AOP_demo.bin` and
   `chirp_configs/vital_signs_AOP_6m.cfg` (use 6m: the 2m config's boxes end
   at Y = 1.75-2 m, short of the couch). TI's 6m config sets
   `sensorPosition 2 0 15`; ours needs a copy with the real mount (1.02 m,
   no tilt). It already includes `bpmCfg`.
4. **Paste TI's "Understanding UART Data Output" page** into the chat: it has
   the frame header and the TLV type numbers the lab page leaves out.
   *Done 2026-12-06:* found in the Toolbox
   (`software_docs/Understanding_UART_Data_Output_Format.html`), along with
   TI's visualizer parser (`tools/visualizers/Applications_Visualizer/common/parseTLVs.py`).
   Findings: same 40-byte header; TLV length = payload only. Vital signs are
   TLV 1040, 136 bytes: uint16 id, uint16 rangeBin, float breathDeviation,
   heartRate, breathRate, float[15] heart waveform, float[15] breath
   waveform. Target list 1010, target index 1011, compressed points 1020,
   presence 1021. TI's parser skips the total-packet-length check for this
   demo, so `split_frames` (which relies on it) may need a fallback.
5. **Code (Claude, offline):** decoders for the lab's TLVs (compressed point
   cloud, target list, target index, presence, vital signs), fake-radar
   frames, tests. Keep the OOB parser working.
   *Done 2026-12-06:* `tracking.py`, compressed points and the length
   fallback in `tlv_parser.py`, `inspect --targets/--vitals`, the lab's
   command names in `LAB_CFG_COMMANDS`. 138 tests pass. The living-room cfg
   (`ti/vital_signs_AOP_6m_livingroom.cfg`, `sensorPosition 1.02 0 0`) dry-runs
   cleanly: 37 commands, 6.4% estimated duty cycle.
6. **Flash the lab firmware** with UniFlash (board in flashing mode). The OOB
   demo can be flashed back later.
   *Done 2026-12-06* from the Mac; details in observed_board.md ("Flashing").
7. **Bring-up, same as for the OOB demo:** `send-config --dry-run`, send,
   `capture --inspect`, then an empty-room baseline and a seated test.
   *2026-12-06:* config accepted (37/37 `Done`); 90 s seated capture: tracked
   in every frame, 63 vital-signs packets (38 "breathing"). A 2-minute
   still capture (nothing on the lap): 84 packets, 58 "breathing", in runs;
   the lab measured the right distance (range bin 39 ~ 2.46 m) throughout.
   Sideways walk: x = left/right, target z is relative to the sensor
   height, the person is level with the board. So the gaps look like a weak
   breathing signal at ~2.4 m, not aim or field of view.

**2026-12-08:** always-on recorder written (`radar record`, the
`radar-recorder` service in `deploy/raspberry-pi/`, pipeline-monitor status
as pipeline `radar`, hourly files, 30-day retention). **Deployed
2026-12-08** from `main` (`b125f7c`): service running (~15 MB), config sent
after a replug, pipeline-monitor shows `radar` with daemon running.
`systemd-analyze verify`: clean; `security`: 0.8 SAFE. Still to do: add `radar` to the
deployed list in ~/projects/pipeline-monitor/docs/plan.md (from a
pipeline-monitor session). setup.sh wasn't executable in `b125f7c`
(run it with `sudo bash` until the fix is deployed).

**2026-12-09:** hourly activity totals for pipeline-monitor's charts
(`summary.py`): presence share and people tracked per UTC hour, written to
`RADAR_SUMMARY_DIR` (`/var/lib/pipeline-summary/radar`) when each hour closes. Not
deployed yet. Deploy after pipeline-monitor's `setup.sh` creates the folder; the
unit gained `--summary-dir` and an optional `ReadWritePaths`. Note: the presence
TLV's format is from TI's docs, not yet confirmed on the board.

**2026-12-11:** pipeline-monitor showed `radar` failing: the radar had stopped
streaming while still connected (0 frames an hour; no USB disconnect at the time;
`get_throttled` 0x0, so not the Pi's power supply). The recorder's resend can't revive
it, as the firmware takes a config once per power-up. A replug fixed it, and so did
`sudo uhubctl -l 3 -a cycle -d 5` (uhubctl 2.6.0 installed on the Pi), followed by the
recorder's own restart. Built the automatic version: `radar record` exits with status 3
on `NoRadarData`/`ConfigError`, and the recorder unit's `OnFailure=` starts the new
root-only `radar-usb-reset.service` (power-cycles hub `RADAR_USB_HUB`, at most once per
10 minutes). **Deployed 2026-12-11** (`8bead3c`; the Pi's clone predated the history
rewrite, so it took a one-time `fetch` + `reset --hard FETCH_HEAD`). Verified on the Pi:
`systemd-analyze security` 1.5 OK; a manual start power-cycled USB (disconnect logged)
and the recorder recovered; killing the recorder started the reset unit via OnFailure=
(refused by the 10-minute limit, as intended). Not yet seen live: the skip for exit
statuses other than 3 (tested locally only). Open: why the
radar freezes (3 unexplained USB disconnects 2026-12-06/08 recovered on their own).

**Next (as of 2026-12-06):**

- Check accuracy: pulse for 30 s and breaths for 60 s during a still
  capture, compared with `inspect --vitals` (the user compares; values
  stay out of the repo).
- Depending on that: move the board closer to the seat (1.2-1.5 m), and/or
  smooth breathing rate (median of recent "breathing" packets) and add a
  "moving" status from target speed.
- Empty-room baseline with the lab firmware.
- Later ideas for this mount: couch occupancy/sitting time, posture
  (z is too noisy for this so far), activity around the room.

Open questions: see "Unverified" in [observed_board.md](observed_board.md).

## People-tracking lab: notes from TI's user guide

- Tracks moving people and keeps tracking them when they sit or lie still.
  Outputs a target list (ID, x/y/z position, velocity, acceleration), a
  target index per point, a presence flag, and vital signs.
- Static tracks are only allowed inside `staticBoundaryBox`; TI recommends its
  NearY be at least 2 m, hence the seat 2-4 m from the board.
  But TI's own `vital_signs_AOP_6m.cfg` uses NearY 0.3, so 1.8-2.3 m to the
  couch should be fine with that config.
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
