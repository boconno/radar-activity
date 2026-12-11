---
name: radar-ops
description: Hands-on procedures for the IWR6843AOP radar and its Pi recorder in this project. Use when the user flashes firmware, the radar stops sending data or rejects its config, the recorder (radar-recorder service) needs checking, restarting, updating or stopping for a manual capture, the config changes, or the user pastes radar or recorder output and asks what it means. Use together with pi-security for anything on the Pi.
---

# Operating the radar and its Pi recorder

The user runs every hardware and Pi command; give exact single-line commands, marked
**Mac** or **Pi**, one step at a time, and say which output is safe to paste. Facts come
from `docs/observed_board.md`; update it when the user reports something new. Pi login
details are in memory (`pi-login`), never in the repo.

## Safe to paste, or not

| Output | Paste? |
|---|---|
| `systemctl status ... --lines=0`, `sudo -u monitor pipelines`, `systemd-analyze` | yes |
| `sudo radar-inspect` (no options), `radar inspect` summary, `du`, `ls`, `df`, `free` | yes: counts, names and sizes |
| `send-config` replies, `capture` done line | yes |
| `--vitals` (heart and breathing rates), `--targets` | **health or location data**: the user's choice; never put values in the repo |
| `journalctl`, file contents, cfg contents | no (ask for counts or a status instead) |

## Rules that bit us

- **Replug before every config.** The lab firmware only accepts a config once after power-up;
  a second `sensorStart` fails. When in doubt: unplug USB, wait 5 s, plug back in.
- **0 bytes from the data port** = the radar restarted (power blip, replug) and lost its
  config. Replug, then resend (or restart the recorder, which sends it itself).
- **One reader per port.** While `radar-recorder` runs, a manual `radar capture` or
  `send-config` fights it for the port. Stop it first, start it after:
  `sudo systemctl stop radar-recorder` / `sudo systemctl start radar-recorder` (Pi).
- **Ports:** use `/dev/serial/by-id/*CP2105*-if00-port0` (CLI, 115200) and `-if01-port0`
  (data, 921600); `ttyUSB` numbers change after a replug. No CP2105 in `lsusb`: try the
  board's other USB connector.

## Flashing firmware (Mac, UniFlash)

1. UniFlash is Intel-only: on Apple silicon install Rosetta 2
   (`softwareupdate --install-rosetta --agree-to-license`).
2. Move the board to the Mac. Switch **S3** (back of the board) from **A** (functional) to
   **6** (flashing), then **unplug and replug USB**: the small button doesn't reset it.
3. UniFlash: device **IWR6843AOP**; port: the CP2105's *first* port,
   `/dev/cu.usbserial-<serial>0` (`ls /dev/cu.*`). "Test Connection" is skipped for serial.
4. Image: the lab's `.bin` from the Radar Toolbox (lives in git-ignored `ti/`, never the
   repo). "Received unexpected data" = no reset after moving S3: replug, retry.
5. Back to **A**, replug, move the board back to the Pi, replug once more before configuring.

## The recorder (Pi)

Full deploy guide: `deploy/raspberry-pi/README.md`. Day to day:

- Health: `systemctl status radar-recorder --no-pager --lines=0; sudo -u monitor pipelines`
- Latest hour: `sudo radar-inspect | tail -8` (counts); `--vitals | tail -40` for readings.
- Space: `sudo du -sh /var/lib/radar-activity/raw && sudo ls /var/lib/radar-activity/raw | wc -l`
  (~2 KB/s, about 180-250 MB a day; 30-day retention).
- pipeline-monitor `radar` row: one run per UTC hour. `NoRadarData`/`CommandTimeout`/
  `CommandFailed` should fix themselves: `radar-usb-reset` power-cycles USB, then the
  recorder retries. Check it ran: `systemctl status radar-usb-reset --no-pager --lines=0`.
  Still failing → replug, then `sudo systemctl restart radar-recorder`.
  `PortNotFound` → USB cable/connector.
- Change the config: `sudo -e /etc/radar-activity/radar.cfg`, replug, restart the service.
- Update the code: merge to `main`, then the README's "Updating" steps (git bundle → `scp`
  → `update.sh`). Check `git ls-files -s deploy/raspberry-pi` shows `100755` for
  `setup.sh`, `update.sh`, `radar-inspect` before bundling.

## Reading vitals output

- Columns: frame, track, range bin (≈ 6.3 cm each), heart rate, breathing rate, breathing
  deviation, status. Bin ≈ distance / 0.063 (bin 35 ≈ 2.2 m).
- Breathing rate comes in ~1.7 breaths/min steps; deviation < 0.02 = "low breathing
  motion" (TI's threshold). Heart rate is a median of the last 10 packets.
- Judge accuracy only against the user's own counts (pulse 30 s, breaths 60 s), in their
  words ("close", "too high"); don't ask for more readings than they offer.
