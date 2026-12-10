#!/usr/bin/env bash
# Installs and enables the Txori Kantua systemd units (issue #29).
#
#   sudo deploy/systemd/install_services.sh                   # ingest, API, backup timer, health monitor
#   sudo deploy/systemd/install_services.sh --with-sensors    # also the MQTT sensor publisher (replaces the legacy station)
#   sudo deploy/systemd/install_services.sh --with-inference  # also microphone -> BirdNET -> MQTT
#   sudo deploy/systemd/install_services.sh --dry-run ...     # show what it would do
#   sudo deploy/systemd/install_services.sh --uninstall       # stop and remove these units; data is kept
#
# Prerequisites, in this order (docs/operations.md):
#   deploy/provision/provision.sh       users txori and txori-monitor, directories, venv
#   deploy/provision/install_app.sh     code in /opt/txori-kantua/app and console scripts in the venv
#   deploy/mosquitto/setup_broker.sh    broker and one credential per service
#
# The legacy station (txori-kantua.service, installed by install_station.py)
# reads the same I2C bus as the sensor publisher. --with-sensors disables it;
# without that option it is left exactly as it is.
#
# Never touches /var/lib/txori-kantua data or the credentials.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
UNIT_DIR=/etc/systemd/system
CONFIG_DIR="${TXORI_CONFIG_DIR:-/etc/txori-kantua}"
VENV_BIN="${TXORI_HOME:-/opt/txori-kantua}/venv/bin"
DATA_DIR="${TXORI_DATA_DIR:-/var/lib/txori-kantua}"

CORE_UNITS=(txori-ingest.service txori-api.service txori-backup.service txori-backup.timer txori-health.service)
CORE_ENABLE=(txori-ingest.service txori-api.service txori-backup.timer txori-health.service)
ALL_OWN_UNITS=("${CORE_UNITS[@]}" txori-sensors.service txori-inference.service)

DRY_RUN=0
UNINSTALL=0
WITH_SENSORS=0
WITH_INFERENCE=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --with-sensors) WITH_SENSORS=1 ;;
    --with-inference) WITH_INFERENCE=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

log() { printf '[services] %s\n' "$*"; }
die() { printf '[services] ERROR: %s\n' "$*" >&2; exit 1; }
run() { if [ "$DRY_RUN" -eq 1 ]; then printf '[services] (dry-run) %s\n' "$*"; else "$@"; fi; }

[ "$(uname -s)" = "Linux" ] || die "only runs on the Raspberry Pi (Linux)"
[ "$DRY_RUN" -eq 1 ] || [ "$(id -u)" -eq 0 ] || die "run with sudo"

if [ "$UNINSTALL" -eq 1 ]; then
  for unit in "${ALL_OWN_UNITS[@]}"; do
    run systemctl disable --now "$unit" 2>/dev/null || true
    run rm -f "$UNIT_DIR/$unit"
  done
  run rm -f "$UNIT_DIR/txori-health.service.d/50-txori-sensors.conf"
  run systemctl daemon-reload
  log "units removed. Data in $DATA_DIR and credentials in $CONFIG_DIR are untouched."
  log "the legacy station, if it was disabled, is restored with: systemctl enable --now txori-kantua.timer"
  exit 0
fi

UNITS=("${CORE_UNITS[@]}")
ENABLE=("${CORE_ENABLE[@]}")
REQUIRED_EXE=(txori-ingest txori-api txori-storage)
REQUIRED_ENV=(ingest)
if [ "$WITH_SENSORS" -eq 1 ]; then
  UNITS+=(txori-sensors.service); ENABLE+=(txori-sensors.service)
  REQUIRED_EXE+=(txori-sensors); REQUIRED_ENV+=(sensors)
fi
if [ "$WITH_INFERENCE" -eq 1 ]; then
  UNITS+=(txori-inference.service); ENABLE+=(txori-inference.service)
  REQUIRED_ENV+=(inference)
fi

# --- prerequisites --------------------------------------------------------------
if [ "$DRY_RUN" -eq 0 ]; then
  id txori >/dev/null 2>&1 || die "user txori does not exist: run deploy/provision/provision.sh"
  id txori-monitor >/dev/null 2>&1 || die "user txori-monitor does not exist: run deploy/provision/provision.sh"
  for exe in "${REQUIRED_EXE[@]}"; do
    [ -x "$VENV_BIN/$exe" ] || die "$VENV_BIN/$exe does not exist: run deploy/provision/install_app.sh"
  done
  for name in "${REQUIRED_ENV[@]}"; do
    [ -r "$CONFIG_DIR/mqtt/$name.env" ] || die "$CONFIG_DIR/mqtt/$name.env is missing: run deploy/mosquitto/setup_broker.sh"
  done
  [ -d "$DATA_DIR" ] || die "$DATA_DIR does not exist: run deploy/provision/provision.sh"
  if [ "$WITH_INFERENCE" -eq 1 ]; then
    [ -d /opt/txori-kantua/models/birdnet-v2.4 ] || die "BirdNET models missing: run deploy/provision/fetch_birdnet.sh"
    log "inference requires the privacy drop-ins of deploy/privacy/ installed and the Pi rebooted (docs/privacy.md)"
  fi
fi

# --- legacy station -----------------------------------------------------------------
HEALTH_DROPIN="$UNIT_DIR/txori-health.service.d/50-txori-sensors.conf"
LISTEN_DROPIN="$UNIT_DIR/txori-kantua.service.d/20-listen-button.conf"
if [ "$WITH_SENSORS" -eq 1 ] && [ -f "$LISTEN_DROPIN" ]; then
  # txori-kantua.service runs listen_station (LCD + button), which does not read
  # the sensors: keep it, and the base health unit already watches all services.
  log "listen-button station installed ($LISTEN_DROPIN): keeping txori-kantua.service"
elif [ "$WITH_SENSORS" -eq 1 ]; then
  log "disabling the legacy station: it shares the I2C bus with the sensor publisher"
  run systemctl disable --now txori-kantua.timer 2>/dev/null || true
  run systemctl stop txori-kantua.service 2>/dev/null || true
  # The monitor reports any stopped unit as not healthy: watch the publisher
  # instead of the disabled station, or the dashboard would show a false failure.
  log "writing $HEALTH_DROPIN"
  if [ "$DRY_RUN" -eq 0 ]; then
    install -d -m 0755 "$(dirname "$HEALTH_DROPIN")"
    cat > "$HEALTH_DROPIN" <<'DROPIN'
# Written by deploy/systemd/install_services.sh --with-sensors (#29).
[Service]
ExecStart=
ExecStart=/opt/txori-kantua/venv/bin/python -m txori_kantua.health.monitor --interval 30 --mqtt \
    --disk-path /var/lib/txori-kantua \
    --service sensors=txori-sensors.service --service broker=mosquitto.service \
    --service ingest=txori-ingest.service --service api=txori-api.service
DROPIN
    chmod 0644 "$HEALTH_DROPIN"
  fi
fi

# --- clock ------------------------------------------------------------------------
# The Pi has no battery-backed clock: wait for the first synchronisation before
# ingest stamps received_at.
if systemctl list-unit-files systemd-time-wait-sync.service >/dev/null 2>&1; then
  run systemctl enable systemd-time-wait-sync.service
else
  log "WARNING: systemd-time-wait-sync.service not found; ingest may start before the clock is synchronised"
fi

# --- units ------------------------------------------------------------------------
for unit in "${UNITS[@]}"; do
  run install -o root -g root -m 0644 "$HERE/$unit" "$UNIT_DIR/$unit"
done
if [ "$DRY_RUN" -eq 0 ] && command -v systemd-analyze >/dev/null 2>&1; then
  systemd-analyze verify "${UNITS[@]/#/$UNIT_DIR/}" || die "systemd-analyze rejects the units"
fi
run systemctl daemon-reload
run systemctl enable "${ENABLE[@]}"
for unit in "${ENABLE[@]}"; do
  case "$unit" in
    *.timer) run systemctl start "$unit" ;;
    *) run systemctl restart "$unit" ;;
  esac
done

if [ "$DRY_RUN" -eq 0 ]; then
  sleep 3
  failed=0
  for unit in "${ENABLE[@]}"; do
    if systemctl is-active --quiet "$unit"; then
      log "active: $unit"
    else
      log "FAIL: $unit is not active -> journalctl -u $unit -n 50"
      failed=1
    fi
  done
  [ "$failed" -eq 0 ] || exit 1
fi
log "done. After a reboot, check with: deploy/systemd/check_recovery.sh"
