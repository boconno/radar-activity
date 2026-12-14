# Always-on radar recorder on the Raspberry Pi

`radar-recorder` records everything the radar sends, around the clock, into hourly
files on the Pi, so recordings don't depend on an SSH session. It shares the Pi with
whoop-pipeline and amex-pipeline and never touches their users, files or services.

Commands are marked **Mac** or **Pi**. Output marked *safe to paste* holds only names,
counts and statuses.

## How it is set up

| What | Where | Who can read it |
|---|---|---|
| Code | `/opt/radar-activity` (a clone of a git bundle) | everyone; only root can change it |
| Recordings: `capture-YYYYMMDDTHHZ.bin`, one per UTC hour | `/var/lib/radar-activity/raw/` | the `radar` user only (0700). They include vital signs |
| Radar config | `/etc/radar-activity/radar.cfg` (your copy) | everyone |
| Settings (no secrets) | `/etc/radar-activity/settings.env` (from `settings.env` here) | everyone |
| Status for pipeline-monitor: hours, results, frame counts | `/var/lib/pipeline-status/radar/status.json` | `radar` and the `pipeline-status` group (0640) |
| Chart totals for pipeline-monitor: hourly presence share and people tracked | `/var/lib/pipeline-summary/radar/summary.json` | `radar` and the `pipeline-summary` group (0640) |

- **`radar`** is a system user with no password, no login shell and no home folder.
- **`radar-recorder`** starts at boot (after network time is synced). On start it
  listens for a few seconds: if the radar is already streaming it just records,
  otherwise it sends `radar.cfg` (after the usual duty-cycle check).
- If the radar goes silent for 60 s it sends the config once more; if that doesn't
  help, it stops and systemd tries again every 2 minutes. The lab firmware only accepts
  a new config after a power-up, so when the radar froze (silent after the resend, or a
  config command failed) the recorder exits with status 3 and **`radar-usb-reset`**
  power-cycles its USB hub with `uhubctl` (hub `RADAR_USB_HUB`, 3 on this Pi 5), the same
  as a replug. The next try 2 minutes later configures the freshly powered radar. It runs
  as root (switching hub power needs it), sandboxed with no capabilities or network, at
  most once per 10 minutes. On a Pi 5 every USB port switches together, so anything else
  on USB drops for a few seconds. Test it: `sudo systemctl start radar-usb-reset` (Pi).
  If it keeps failing anyway: **unplug and replug the board**.
- Files older than **30 days** are deleted at each new hour (`RADAR_RETENTION_DAYS`).
  At ~11 frames/s that's roughly 200-250 MB a day, so up to about 7.5 GB.
- Sandboxed: read-only system and code, no network, no home folders, no capabilities,
  and access only to USB serial devices (`dialout` group for this service only).
  Memory capped at 250 MB, lower CPU and disk priority.
- **pipeline-monitor:** each UTC hour is one "run": success if frames arrived, failure
  (`NoRadarData`, `PortNotFound`, `ConfigError`, ...) otherwise. Only counts and times.
  At each hour's end it also writes that hour's **activity totals** for the dashboard's
  charts: the percent of frames with the presence flag set, and the average number of
  people tracked (`src/radar_activity/summary.py`, last 30 days kept). Never positions,
  heights or vital signs. The folder comes from pipeline-monitor's `setup.sh`; until it
  exists nothing is written. Check after an hour: `sudo -u monitor-data pipeline-summaries`
  (*safe to paste*: series names, point counts and dates; never paste `summary.json`).

**While the recorder runs, don't run `radar capture` or `radar send-config` by hand**:
two programs reading one serial port each get half the data. Stop it first
(`sudo systemctl stop radar-recorder`) and start it again afterwards.

## 0. Check the Pi has room (Pi)

```sh
uname -m
df -h /var/lib
free -h
```
*Safe to paste.* You want `aarch64` and at least ~10 GB free on `/var/lib`.

## 1. Copy the code over (Mac, then Pi)

The code travels as a git bundle: committed files only, never `data/` or `ti/`.
```sh
git -C ~/projects/radar-activity bundle create ~/radar-activity.bundle main     # Mac
scp ~/radar-activity.bundle <user>@<pi>.local:                                   # Mac
rm ~/radar-activity.bundle                                                       # Mac
```
```sh
sudo git clone -q -b main ~/radar-activity.bundle /opt/radar-activity           # Pi
less /opt/radar-activity/deploy/raspberry-pi/setup.sh                           # Pi: read it first
sudo /opt/radar-activity/deploy/raspberry-pi/setup.sh                           # Pi
rm ~/radar-activity.bundle                                                      # Pi
```
The first run creates the `radar` user and installs everything, but doesn't start the
recorder yet (no config). *Safe to paste:* its output.

## 2. Add the status folder for pipeline-monitor (Pi)

Order matters: the `radar` user must exist (step 1), and the folder must exist before
the recorder starts, or its sandbox can't write there.

1. Add the entry. It adds nothing if the entry is already there, and needs no editor
   (text pasted with a `sudo -e` command can end up typed into the file):
   ```sh
   sudo grep -q '^name = "radar"' /etc/pipeline-monitor/pipelines.toml || printf '\n[[pipeline]]\nname = "radar"\nunit = "radar-recorder.service"\nuser = "radar"\n' | sudo tee -a /etc/pipeline-monitor/pipelines.toml >/dev/null
   sudo grep '^name' /etc/pipeline-monitor/pipelines.toml
   python3 -c "import tomllib; tomllib.load(open('/etc/pipeline-monitor/pipelines.toml','rb')); print('toml ok')"
   ```
   *Safe to paste:* the names and `toml ok`.
2. Re-run pipeline-monitor's `setup.sh` from a fresh clone of its bundle, **without**
   `--key` (see pipeline-monitor's `deploy/raspberry-pi/README.md`).

## 3. Add the radar config and start (Pi)

The config is a copy of TI's lab config with your mount's `sensorPosition`; it stays out
of the repo, so copy it in by hand:
```sh
sudo install -o root -g root -m 0644 ~/radar-activity/ti/vital_signs_AOP_6m_livingroom.cfg /etc/radar-activity/radar.cfg
sudo /opt/radar-activity/deploy/raspberry-pi/setup.sh
```
*Safe to paste:* the output. It ends with the service status.

## 4. Check it (Pi)

```sh
sudo systemd-analyze verify /etc/systemd/system/radar-recorder.service
systemd-analyze security radar-recorder --no-pager | tail -1
systemctl status radar-recorder --no-pager --lines=0
sudo -u monitor pipelines
sudo radar-inspect | tail -8
```
*Safe to paste:* all of it. `pipelines` shows `radar` as `unknown` or running until the
first full hour ends. `radar-inspect` without options prints counts only.
`sudo radar-inspect --vitals | tail` shows heart and breathing rates: health data, read
it yourself.

## 5. Data platform: daily transform and backfill (Pi, once)

Joins radar to the data platform ([insights](https://github.com/boconno/insights)):
`radar-transform.timer` builds the hourly activity mart at 04:15 and exports it to
`/var/lib/platform-export/radar` (counts only; see `docs/relationships.md`). It runs as
the `radar` user, with no network, in the same private folder as the recorder.

Order matters, as in step 2:
1. pipeline-monitor entry for the transform (added the same way as in step 2), then re-run
   pipeline-monitor's `setup.sh` (without `--key`) so `/var/lib/pipeline-status/radar-transform` exists:
   ```sh
   sudo grep -q '^name = "radar-transform"' /etc/pipeline-monitor/pipelines.toml || printf '\n[[pipeline]]\nname = "radar-transform"\nunit = "radar-transform.service"\nuser = "radar"\ntimer = "radar-transform.timer"\n' | sudo tee -a /etc/pipeline-monitor/pipelines.toml >/dev/null
   sudo grep '^name' /etc/pipeline-monitor/pipelines.toml
   python3 -c "import tomllib; tomllib.load(open('/etc/pipeline-monitor/pipelines.toml','rb')); print('toml ok')"
   ```
2. The export folder comes from insights' `setup.sh` (its `DOMAINS` list includes radar).
3. Update this repo (below). setup.sh installs dbt (`--extra transform`), the new units,
   restarts the recorder with `--landing-dir`, and enables the timer.
4. Land the past hours from the capture files still on disk (up to 30 days; this reads
   them, so it can take a while; counts only are written):
   ```sh
   sudo systemd-run --uid=radar --gid=radar --wait --pipe --nice=15 \
     -p MemoryMax=300M -p ProtectSystem=strict -p ReadWritePaths=/var/lib/radar-activity -p PrivateNetwork=yes \
     /opt/radar-activity/.venv/bin/radar backfill \
     --raw-dir /var/lib/radar-activity/raw --landing-dir /var/lib/radar-activity/landing
   ```
   *Safe to paste:* the last line (`landed N hours; skipped M`).
5. Run the first build now instead of waiting for 04:15:
   ```sh
   sudo systemctl start radar-transform.service
   systemctl status radar-transform --no-pager --lines=0
   sudo ls -l /var/lib/platform-export/radar
   sudo -u monitor pipelines
   ```
   *Safe to paste:* all of it (states, file names, sizes, counts).

Checks:
```sh
sudo systemd-analyze verify /etc/systemd/system/radar-transform.service
systemd-analyze security radar-transform --no-pager | tail -1
systemctl list-timers radar-transform.timer --no-pager
```

## Updating (Mac, then Pi)

Merge to `main` first, then:
```sh
git -C ~/projects/radar-activity bundle create ~/radar-activity.bundle main     # Mac
scp ~/radar-activity.bundle <user>@<pi>.local:                                   # Mac
sudo /opt/radar-activity/deploy/raspberry-pi/update.sh ~/radar-activity.bundle  # Pi
rm ~/radar-activity.bundle                                                      # Pi (and Mac)
```
To change the config: edit with `sudo -e /etc/radar-activity/radar.cfg`, unplug and
replug the board, then `sudo systemctl restart radar-recorder`.
