#!/usr/bin/env bash
# Set up (or update) the radar recorder on the Raspberry Pi: 64-bit Raspberry Pi OS.
# Runs as root, so read it first. Safe to run again: update.sh runs it after pulling.
# It never touches whoop-pipeline's or amex-pipeline's users, files or services.
#
#   sudo git clone -q -b main ~/radar-activity.bundle /opt/radar-activity   (see README.md)
#   sudo /opt/radar-activity/deploy/raspberry-pi/setup.sh
#
# Layout it creates (see README.md in this folder):
#   /opt/radar-activity                 the code, owned by root: the service can't change it
#   /var/lib/radar-activity/raw         hourly recordings, owned by "radar", mode 0700
#   /etc/radar-activity/settings.env    settings (no secrets)
#   /etc/radar-activity/radar.cfg       the radar config: you copy it there (README step 3)
set -euo pipefail

APP=/opt/radar-activity
ETC=/etc/radar-activity
HERE="$APP/deploy/raspberry-pi"
SERVICE_USER=radar
SERVICE=radar-recorder
UV_VERSION=0.13.5 # the same version amex-pipeline's setup installs

[[ $EUID -eq 0 ]] || { echo "error: run with sudo" >&2; exit 2; }
[[ $(uname -m) == aarch64 ]] || { echo "error: needs a 64-bit OS (aarch64)" >&2; exit 2; }
[[ -f $APP/pyproject.toml ]] || { echo "error: clone the repo to $APP first" >&2; exit 2; }

echo "== packages"
apt-get install -y --no-install-recommends git curl ca-certificates python3 uhubctl

echo "== uv $UV_VERSION"
if [[ $(uv --version 2>/dev/null | awk '{print $2}') != "$UV_VERSION" ]]; then
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" |
    env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi

echo "== service user: $SERVICE_USER (no login shell, no home folder)"
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --user-group --no-create-home \
    --home-dir /var/lib/radar-activity --shell /usr/sbin/nologin "$SERVICE_USER"
fi
# Not added to dialout: only the service gets serial access (SupplementaryGroups=).

echo "== code: owned by root, read-only for the service"
chown -R root:root "$APP"
chmod -R go-w "$APP"
# Python 3.13: the system's if it has it, otherwise a copy uv keeps inside $APP (root-owned).
(cd "$APP" && UV_PYTHON_INSTALL_DIR="$APP/.python" uv sync --locked --no-dev --extra transform --python 3.13)

echo "== settings"
install -d -o root -g root -m 0755 "$ETC"
install -o root -g root -m 0644 "$HERE/settings.env" "$ETC/settings.env"
install -o root -g root -m 0755 "$HERE/radar-inspect" /usr/local/bin/radar-inspect

echo "== service"
install -o root -g root -m 0644 "$HERE/$SERVICE.service" "/etc/systemd/system/$SERVICE.service"
# Power-cycles the radar's USB hub when it freezes; started only by the recorder's OnFailure=.
install -o root -g root -m 0644 "$HERE/radar-usb-reset.service" /etc/systemd/system/radar-usb-reset.service
install -o root -g root -m 0644 "$HERE/radar-transform.service" /etc/systemd/system/radar-transform.service
install -o root -g root -m 0644 "$HERE/radar-transform.timer" /etc/systemd/system/radar-transform.timer
systemctl daemon-reload
if [[ ! -f $ETC/radar.cfg ]]; then
  echo "   $ETC/radar.cfg is missing: copy your config there (README step 3), then run"
  echo "   this script again. The recorder is installed but not started."
  exit 0
fi
"$APP/.venv/bin/radar" send-config "$ETC/radar.cfg" --dry-run | tail -1
systemctl enable "$SERVICE.service"
systemctl restart "$SERVICE.service"
echo "== daily transform (dbt build + platform export at 04:15)"
systemctl enable --now radar-transform.timer
systemctl list-timers radar-transform.timer --no-pager | head -2

echo "== done"
systemctl --no-pager --lines=0 status "$SERVICE.service" || true
