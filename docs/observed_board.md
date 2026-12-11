# Observed board behaviour

What has actually been seen on the real IWR6843AOP running the OOB demo. The
user reported these from the CLI port. Anything not listed here is an
assumption; see "Unverified" below.

## Board and firmware (reported 2026-11-21, from `version`)

| | |
|---|---|
| Platform | xWR68xx |
| mmWave SDK | 03.06.02.00 |
| Device | IWR68XX QM non-secure AOP ES 02.00 |
| EVM revision | Rev G (printed on the front; reported 2026-12-06) |
| S3 (back) | marked "A" and something like "6". **A = functional** (runs the flashed firmware), **"6" = flashing**: confirmed by a successful flash, 2026-12-06 |

## Flashing (2026-12-06, from the Mac)

- UniFlash for macOS is Intel-only; on Apple silicon it needs Rosetta 2
  (`softwareupdate --install-rosetta --agree-to-license`).
- Device entry: **IWR6843AOP** (UniFlash checked the .bin header against it).
  Port: the CP2105's first port, `/dev/cu.usbserial-<serial>0` (the same
  interface as `if00`/CLI on the Pi). "Test Connection" doesn't apply to
  serial and just says it's skipping.
- First attempt failed with `Received unexpected data` / `Not able to connect
  to serial port`: the board hadn't been reset after moving S3. The button
  pressed as NRST didn't reset it; **unplugging and replugging USB did**.
- Flashed `vital_signs_tracking_6843AOP_demo.bin` (Radar Toolbox 4.30): erase
  ~13 s, download ~75 s, `Program Load completed successfully`.
| RF firmware | 06.03.02.06.20.08.11 (patch 00.00.00.00.00.00.00) |
| mmWaveLink | 01.02.06.06 |

The `version` reply also includes lot/wafer/die identifiers. They're
deliberately not recorded here.

## Connection (reported 2026-11-21, Raspberry Pi 5)

- USB bridge: Silicon Labs CP2105 (`10c4:ea70`), driver `cp210x`, two ports.
- **CLI port: interface `if00`** (`ttyUSB0`), confirmed by `version` replying
  `Done` at 115200 baud with the `\n` terminator.
- **Data port: interface `if01`** (`ttyUSB1`) at 921600 baud, confirmed by
  a capture on 2026-11-21.
- Use the stable `/dev/serial/by-id/usb-Silicon_Labs_CP2105_..._-if00-port0` /
  `-if01-port0` paths. The `ttyUSB` numbers can change after a replug.
- The board has two USB connectors, and the first one tried showed no USB
  device at all. If `lsusb` shows no CP2105, try the other connector.
- **Freezes (2026-12-11):** after days of running, the radar stopped sending frames
  without dropping off USB. Cutting USB power fixed it: by replug, or on the Pi 5 with
  `uhubctl -l 3` (hub 3 = the radar's USB 2 root hub; hub 4, its USB 3 partner, switches
  with it). Pi 5 root hubs report per-port power switching (`ppps`).

## CLI port replies

### Success (reported 2026-11-15)

After a command, the firmware prints:

1. the command's output, if any
2. `Done`
3. the prompt `mmwDemo:/>`, with no trailing newline

### Unknown command (reported 2026-11-15)

The exact reply to an unknown command:

```
'notacommand' is not recognized as a CLI command
mmwDemo:/>
```

There is **no** `Done` after an error. The sender stops at the error line, so
it doesn't wait for a `Done` that never comes.

`not recognized` is therefore an **observed** error marker
(`OBSERVED_ERROR_MARKERS` in `cli_config.py`). The other markers (`error`,
`invalid usage`, `exception`) are still guesses.

### Echo (reported 2026-11-15)

Typed commands appeared right after the prompt, e.g. `mmwDemo:/>version`,
while the terminal program had local echo off. So the board **probably echoes**
input. The earlier note that commands were not echoed was wrong.

The sender works with or without the echo: it skips a line equal to the sent
command (after removing a leading prompt) and never waits for one. The test
fakes default to echoing (`done_reply`) and keep a no-echo variant
(`no_echo_done_reply`).

## `help` command list (reported 2026-11-15)

These are the 37 command names this firmware lists, stored as
`KNOWN_COMMANDS` in `cli_config.py`. `radar send-config` warns about anything
else.

```
sensorStart sensorStop guiMonitor cfarCfg multiObjBeamForming calibDcRangeSig
clutterRemoval adcbufCfg compRangeBiasAndRxChanPhase measureRangeBiasAndRxChanPhase
aoaFovCfg cfarFovCfg extendedMaxVelocity bpmCfg CQRxSatMonitor CQSigImgMonitor
analogMonitor lvdsStreamCfg configDataPort queryDemoStatus calibData idlePowerCycle
idlePowerDown help version flushCfg dfeDataOutputMode channelCfg adcCfg profileCfg
chirpCfg frameCfg advFrameCfg subFrameCfg lowPower contModeCfg bpmCfgAdvanced
```

Effects on the code:

- The advanced-frame command is spelled `advFrameCfg` here, not
  `advancedFrameCfg`. The duty-cycle estimator treats both as unsupported and
  refuses unless `--force` is given.
- `contModeCfg` (continuous-wave mode) exists. The frame-based duty-cycle
  formula can't bound it, so the estimator refuses it unless `--force` is given.

## First real config and capture (2026-11-21)

### Config

- Source: TI mmWave Demo Visualizer 3.6.0.0, platform xWR68xx_AOP, SDK 3.6,
  "Best Range Resolution", 10 fps. The file is kept in the git-ignored `ti/`
  folder.
- The board accepted all 29 configuration commands, which confirms the
  argument counts the duty-cycle estimator expects: `profileCfg` 14,
  `chirpCfg` 8, `frameCfg` 7. Estimated duty cycle: 20.0% (ramp-only 2.7%).
- `sensorStop` on a freshly booted board replied
  `Ignored: Sensor is already stopped`, then `Done`.
- **`sensorStart` was rejected:**
  `Error: Full configuration must be provided before sensor can be started the first time`.
  This makes `error` an **observed** error marker. Our reader stops at the
  error line, so whether anything follows it is unknown.
- **Fix:** add `bpmCfg -1 0 0 1` (BPM disabled) before `sensorStart`. The
  firmware's `help` lists `bpmCfg`, and the Visualizer config doesn't include
  it. With the line added, and the board power-cycled first, all 31 commands
  succeeded and frames arrived. Both changes were made at once, so strictly
  it's not proven which one did it. The incomplete-config error points to the
  missing command.
- The radar was stopped afterwards with `sensorStop` → `Done`.

### Capture (`radar capture --inspect --save`, then `radar inspect`)

- **Header length: 40 bytes.** 10/10 frames parsed cleanly at 40, and 0/10 at
  44 (the 44 parse read garbage: "TLV type 112, length 1015412031").
- **TLV `length` counts the payload only.** All five TLVs per frame parse with
  no overrun and fewer than 32 bytes of padding.
- TLV types in every frame: 1 (points), 2 (range profile), 6 (stats),
  7 (point side info), 9 (temperature stats).
- Points per frame: 5–8 (mean 6.2). Static clutter removal was off, so static
  objects are included. Every frame's point count matched `num_detected_obj`.
- First frame size: 800 bytes. Corrupt frames: 0. Dropped bytes: 0.

## Point coordinates: walking test (2026-11-21)

Setup: board standing on a shelf, face pointing into the room. A person
started about 3 m in front and walked slowly toward it. Same config as above
(`_bpm` copy). 100 frames, inspected with `radar inspect --points`.

- **y = straight out of the board's antenna face. Units are metres.** Points
  on the person stayed near x ~ 0 while y carried almost the whole range,
  shrinking ~2.15 -> ~1.66 m over the frames shown.
- **x and z** are the two directions across the board's face. Which one is
  left/right and which is up/down depends on how the board is turned, and
  isn't pinned down yet.
- **Negative velocity = approaching.** The person showed -0.121 m/s while the
  range decreased. Still objects show 0.000.
- Velocity comes in steps of ~0.12 m/s (cfg: 0.13 m/s resolution). This
  cfg's maximum radial velocity is 1 m/s, **below normal walking speed**
  (~1.2-1.5 m/s), so faster movement will alias. Use a cfg with a higher
  maximum velocity for activity sensing.
- Artifacts seen:
  - points at 0.044 m in every frame: one range bin, the radar's own
    near-field echo (`calibDcRangeSig` is disabled in this cfg)
  - a still pair at ~0.35 m: something close to the board
  - two points at the same range but different angles
    (`multiObjBeamForming` is on)
  - points at ~7.4-7.9 m moving in step with the person: multipath
    reflections off walls, not real targets

An earlier capture with the board lying flat, face up, put the ceiling fan
and a wall-mounted bike (~2.1 m away) along +y and the horizontal directions.
That's consistent with y being out of the face.

## Living-room mount (2026-11-22)

Board about 1.5 m high at one end of a long room, looking down its length
(room about 3.4 m wide; a second room continues beyond about 3.7 m; the far
wall at about 8.6 m). Same `_bpm` cfg as above.

### Empty-room baseline

100 frames, 5-6 points per frame (mean 5.3), every velocity 0.000:

| Range | Probably |
|---|---|
| 0.044 m (two points) | the board's own echo |
| 0.92 m (27/100 frames) | furniture close to the board, low and to one side |
| 2.62 m (two points, same range bin, different angles) | the ceiling light, and low furniture |
| 8.63 m | the far wall |

With the 15 dB CFAR threshold only strong reflectors show up; most
furniture and wall hangings don't.

`sensorStart` once replied `Debug: Init Calibration Status = 0x1ffe` before
`Done`. The sender treats it as an informational line.

### Axes in this mount (walk across the room, wall to wall)

- A person crossing the room about 4.5 m out moved z over about 3.3 m
  (the room's width) while x stayed within about ±0.5 m. **In this mount,
  z = left/right and x = up/down.** The board is turned about 90° from the
  shelf test, which is why that note couldn't settle it.
- +x is probably up (the ceiling light is at x = +0.82). The sign of z is
  not confirmed; the two low furniture points on one wall are both at -z.
- Points at about 8.85 m with z about -8 are reflections of the person
  (multipath), not real objects.

### Seated person beside the board: not detected

A person sitting still about 0.5-1 m from the board, to the side and below
it, added no stable points: 4.0 points per frame (fewer than empty), one new
point in one frame of 101, and the 0.92 m furniture point disappeared
(probably blocked). The seat is at the edge of the field of view, in the
near-field zone, and a seated person barely moves. The OOB demo is not enough
for this; see [progress.md](progress.md) for the people-tracking plan.

### Near-field echo changed between runs

The baseline showed the 0.044 m pair in every frame. The two later runs
showed a single point at 0.087 m instead (and the walk run had both).
Something within about 10 cm of the board changed. Redo the empty-room
baseline after any change to the mount.

## Unverified

- Error reply wording beyond `not recognized` and `Error:`
  (`invalid usage` and `exception` are still guesses).
- Which `profileCfg` positions hold idleTime (3rd) and rampEndTime (5th).
  The counts are confirmed; the positions come from SDK documentation.
- The sign of z (which wall is +z) in the living-room mount, and whether +x
  is up.
- Vital Signs With People Tracking lab (sizes, framing and CLI replies are
  now verified; see the 2026-12-06 sections): whether the heart and
  breathing rates are accurate; the sign of the target x (which side is +x) and
  why `sensorPosition`'s height isn't added to target z; whether header
  `num_detected_obj` equals the decoded compressed-point count; the lab's
  `help` command list (`LAB_CFG_COMMANDS` comes from TI's cfg file).

## Vital Signs With People Tracking lab: config (2026-12-06, Pi)

`ti/vital_signs_AOP_6m_livingroom.cfg` (TI's `vital_signs_AOP_6m.cfg` with
`sensorPosition 1.02 0 0`), sent right after the board was plugged in:

- All 37 commands replied `Done`, including every `LAB_CFG_COMMANDS` name.
  Same reply format as the OOB firmware (the sender needed no changes).
- `sensorStop` on a fresh boot: `Ignored: Sensor is already stopped`, then `Done`.
- `sensorStart`: `Debug: Init Calibration Status = 0xffe`, then `Done`.

## Vital Signs With People Tracking lab: first capture (2026-12-06, Pi)

90 s, one person: started on the Pi, walked to the couch (~1.8-2.3 m from
the board) and sat still facing it.

- 1001 frames (~11/s, matching 90 ms frames), 0 corrupt, 0 dropped bytes,
  **0 length mismatches**: `total_packet_len` is correct for this lab, so
  the fallback isn't needed (kept as a safeguard). Header is 40 bytes.
- TLV types (frames containing each): 1010 target list 1001, 1011 target
  index 250, 1020 compressed points 249, 1021 presence 1001, 1040 vital
  signs 63. **1012 (target height) is never sent** by this lab.
- Every frame had points-TLV/header agreement (0 frames with
  `num_detected_obj > 0` but no points TLV); 752 frames had no points at
  all (still scene).
- Target list, presence and vital-signs payloads all decoded at TI's
  documented sizes (112 and 136 bytes) with no errors.
- **The seated person was tracked in 1001/1001 frames, one track ID
  throughout**, presence = 1 in every frame. (The OOB demo missed a seated
  person entirely.)
- Vital-signs packets arrive every **16** frames (frame numbers step by 16)
  with `vitalsign 15 300`, so ~1.44 s apart. 63 in 90 s. Status as
  computed by `VitalsSmoother`: breathing 38, low breathing motion 25.
  Whether the rates are accurate is not checked yet.
- The low-breathing packets came in runs during the seated part (longest:
  9 packets, ~13 s), not only while sitting down. Breathing deviation sat
  mostly between 0 and ~0.045, i.e. close to TI's 0.02 threshold. Breathing
  rate jumped a lot between consecutive packets and looks quantised;
  heart rate (median of 10) was steady. Values aren't recorded here.

## Vital Signs lab: axes in the TV-shelf mount (2026-12-06)

Board on the tank lid under the TV, 1.02 m high, facing the couch. A person
walked slowly sideways along the front of the couch and back (30 s,
target list sampled every 20th frame):

- **x = left/right**: x swept from about -0.8 to +1.7 m. This mount matches
  the lab's convention (unlike the 2026-11-22 mount, where x was up/down).
- y (out of the face) stayed 1.6-2.15 m: the couch front is ~1.65-1.95 m
  out, consistent with the measured 6 ft.
- z stayed between -0.8 and +0.4, mostly near 0, for a standing, walking
  person. Seated (earlier capture): z = 0.19. **The target z is relative to
  the sensor height, not the floor**: the same capture's points (sensor
  frame) 1-3 m out averaged z = -0.01 (15884 points), matching the target z,
  although `sensorPosition 1.02 0 0` was sent. So the person was level with
  the board, well inside `fovCfg`'s ±20° elevation. z is noisy (±0.4 m), so
  it can't tell sitting from standing as is.
- Vital-signs range bin 39 matches the seated person's range (~2.5 m) if a
  bin is ~6.3 cm (128-point range FFT of this chirp), not the 8.4 cm
  quoted in TI's guide (that's the range resolution).
