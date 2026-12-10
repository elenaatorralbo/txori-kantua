#!/usr/bin/env bash
# Installs the whole Txori Kantua station on a Raspberry Pi 5 with one command.
#
#   sudo deploy/install_all.sh        # same as: make install
#
# Start from Raspberry Pi OS Trixie 64-bit with network access and the Grove
# hardware connected (docs/operations.md, Wiring). Then reboot: everything
# starts on its own, without logging in.
#
# Idempotent: run it again after "git pull" to update (make update). It never
# deletes the data (/var/lib/txori-kantua), the MQTT credentials
# (/etc/txori-kantua/mqtt) or the Grafana admin password (/root).
#
# What it installs, in order (each step can be run alone with the script it
# names):
#   1 base system: packages, I2C, user txori, venv   deploy/provision/provision.sh
#   2 privacy: zram-only swap, no core dumps, journal limits   deploy/privacy, deploy/journald
#   3 application in /opt/txori-kantua (pinned versions)   deploy/provision/install_app.sh
#   4 BirdNET V2.4 FP32 model   deploy/provision/fetch_birdnet.sh
#   5 Grove drivers (Seeed grove.py) and lgpio for the button and the LCD
#   6 Mosquitto with ACL and one credential per service   deploy/mosquitto/setup_broker.sh
#   7 services: station (button + LCD), sensors, inference, ingest, API,
#     health, backup, species photos   deploy/systemd/install_services.sh
#   8 public page on port 80 (Caddy)   deploy/caddy/Caddyfile, web/
#   9 Grafana, dashboards and the read-only "demo" user   deploy/grafana/install_grafana.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP_HOME=/opt/txori-kantua
UNIT_DIR=/etc/systemd/system
# Seeed grove.py has no release for the Pi 5: pinned to the commit verified on 3/12/2026.
GROVE_REPO=https://github.com/Seeed-Studio/grove.py.git
GROVE_COMMIT=15505cb

step() { printf '\n[install] ===== %s\n' "$*"; }
log() { printf '[install] %s\n' "$*"; }
die() { printf '[install] ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run with sudo (or: make install)"
[ "$(uname -m)" = aarch64 ] || die "this installs a Raspberry Pi 5 with 64-bit Raspberry Pi OS"
[ -f "$REPO/pyproject.toml" ] || die "run it from a checkout of the repository"

step "1/9 base system"
apt-get update -qq
apt-get install -y --no-install-recommends \
  python3 python3-venv python3-pip python3-lgpio git ca-certificates curl sqlite3 alsa-utils unzip
if command -v raspi-config >/dev/null 2>&1; then
  if [ "$(raspi-config nonint get_i2c)" != "0" ]; then
    raspi-config nonint do_i2c 0
    log "I2C enabled (takes effect after the reboot)"
  else
    log "I2C already enabled"
  fi
fi
"$REPO/deploy/provision/provision.sh"
usermod -aG audio,i2c,gpio txori

step "2/9 privacy safeguards"
install -D -m 0644 "$REPO/deploy/privacy/90-txori-zram-only.conf" /etc/rpi/swap.conf.d/90-txori-zram-only.conf
install -D -m 0644 "$REPO/deploy/privacy/90-txori-no-coredump.conf" /etc/systemd/coredump.conf.d/90-txori-no-coredump.conf
install -D -m 0644 "$REPO/deploy/journald/90-txori-journal.conf" /etc/systemd/journald.conf.d/90-txori-journal.conf
systemctl disable --now rpi-zram-writeback.timer 2>/dev/null || true
systemctl restart systemd-journald
log "swap stays in RAM from the next boot (no writeback to the SD card)"

step "3/9 application"
"$REPO/deploy/provision/install_app.sh" --with-dev   # pytest too, for make hardware-test
install -D -m 0644 "$REPO/tools/fetch_species_media.py" /usr/local/lib/txori-kantua/fetch_species_media.py
install -m 0755 "$REPO/deploy/provision/txori-safe-off" /usr/local/sbin/txori-safe-off

step "4/9 BirdNET model"
if [ -d "$APP_HOME/models/birdnet-v2.4/fp32/labels" ]; then
  log "already in $APP_HOME/models/birdnet-v2.4"
else
  "$REPO/deploy/provision/fetch_birdnet.sh" --only fp32
fi

step "5/9 Grove drivers"
if [ -d "$APP_HOME/grove.py/grove" ]; then
  log "grove.py already in $APP_HOME/grove.py"
else
  git clone --quiet "$GROVE_REPO" "$APP_HOME/grove.py"
  git -C "$APP_HOME/grove.py" checkout --quiet "$GROVE_COMMIT"
  log "grove.py $GROVE_COMMIT installed"
fi
# lgpio cannot be built inside the venv (it needs swig): expose the apt module.
install -d -m 0755 "$APP_HOME/syslibs"
ln -sf /usr/lib/python3/dist-packages/lgpio.py "$APP_HOME/syslibs/"
ln -sf /usr/lib/python3/dist-packages/_lgpio*.so "$APP_HOME/syslibs/"

step "6/9 MQTT broker"
"$REPO/deploy/mosquitto/setup_broker.sh"

step "7/9 services"
# The station: the listen-button drop-in turns txori-kantua.service into the
# button + LCD station. Installed before install_services.sh, which then keeps it.
install -m 0644 "$REPO/deploy/systemd/txori-kantua.service" "$UNIT_DIR/"
install -m 0644 "$REPO/deploy/systemd/txori-kantua.timer" "$UNIT_DIR/"
install -d -m 0755 "$UNIT_DIR/txori-kantua.service.d"
install -m 0644 "$REPO/deploy/systemd/txori-kantua.service.d/20-listen-button.conf" "$UNIT_DIR/txori-kantua.service.d/"
install -D -m 0644 "$REPO/deploy/polkit/50-txori-listen.rules" /etc/polkit-1/rules.d/50-txori-listen.rules
install -m 0644 "$REPO/deploy/systemd/txori-species-media.service" "$UNIT_DIR/"
# install_services.sh --with-sensors wrote this drop-in when the station was
# the legacy one; with the listen station the base unit watches everything.
rm -f "$UNIT_DIR/txori-health.service.d/50-txori-sensors.conf"
systemctl daemon-reload
"$REPO/deploy/systemd/install_services.sh" --with-sensors --with-inference
systemctl enable txori-kantua.timer txori-species-media.service
systemctl restart txori-kantua.service

step "8/9 public page"
apt-get install -y --no-install-recommends caddy
install -d -o root -g root -m 0755 "$APP_HOME/web" "$APP_HOME/web/data"
install -d -o txori -g txori -m 0755 "$APP_HOME/web/species"
chown -R txori:txori "$APP_HOME/web/species"
install -m 0644 "$REPO"/web/index.html "$REPO"/web/app.js "$REPO"/web/style.css "$APP_HOME/web/"
install -m 0644 "$REPO/src/txori_kantua/species_names.json" "$APP_HOME/web/data/names.json"
install -m 0644 "$REPO/deploy/caddy/Caddyfile" /etc/caddy/Caddyfile
systemctl enable caddy
systemctl restart caddy
# Photos and texts download in the background (first time: a few minutes).
systemctl start --no-block txori-species-media.service

step "9/9 Grafana"
"$REPO/deploy/grafana/install_grafana.sh"

step "done"
"$REPO/deploy/check_station.sh" || true
cat <<EOF

  Public page: http://$(hostname).local/
  Grafana:     http://$(hostname).local:3000/   (user demo, password in README.md)

  Reboot once (sudo reboot) so I2C and zram-only swap take effect,
  then check with: make check
EOF
