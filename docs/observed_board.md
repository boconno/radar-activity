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

## Unverified

- Error reply wording beyond `not recognized` and `Error:`
  (`invalid usage` and `exception` are still guesses).
- Which `profileCfg` positions hold idleTime (3rd) and rampEndTime (5th).
  The counts are confirmed; the positions come from SDK documentation.
- Units and axes of point x/y/z against a known target at a measured distance.
