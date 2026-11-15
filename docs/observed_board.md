# Observed board behaviour

What has actually been seen on the real IWR6843AOP running the OOB demo. The
user reported these from the CLI port. Anything not listed here is an
assumption; see "Unverified" below.

Firmware version: not recorded yet. Running `version` on the CLI port prints it.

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

## Unverified

- Data port: header length 40 vs 44, and whether TLV `length` includes the
  8-byte TLV header. Check with `radar capture --inspect` or `radar inspect`.
- Error reply wording other than `not recognized`.
- Argument counts and positions for `profileCfg` (14), `chirpCfg` (8) and
  `frameCfg` (7) on this firmware.
- Which line terminator the board expects. The sender defaults to `\n`, and
  the terminator used in the reported terminal session wasn't recorded.
