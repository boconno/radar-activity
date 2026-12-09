#!/usr/bin/env bash
# Update the Pi's code from a git bundle copied over from the Mac (see README.md), then
# re-run setup, which restarts the recorder:
#   sudo /opt/radar-activity/deploy/raspberry-pi/update.sh ~/radar-activity.bundle
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "error: run with sudo" >&2; exit 2; }
BUNDLE=${1:?usage: update.sh <path to radar-activity.bundle>}
git -C /opt/radar-activity bundle verify "$BUNDLE" >/dev/null
git -C /opt/radar-activity pull --ff-only "$BUNDLE" main
exec /opt/radar-activity/deploy/raspberry-pi/setup.sh
