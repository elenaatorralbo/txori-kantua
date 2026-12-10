#!/usr/bin/env bash
# Quick health check of the whole station (make check). Read-only.
#
#   deploy/check_station.sh            # sudo gives the data rows too
#
# Exit code 0 when every service is up, the public page, the API and Grafana
# answer, and a sensor reading arrived in the last 2 minutes; 1 otherwise.
# For the full post-reboot report of #29 use deploy/systemd/check_recovery.sh.
set -uo pipefail

DB="${TXORI_DATABASE:-/var/lib/txori-kantua/events.sqlite}"
HOST="$(hostname).local"
ok=1
green() { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
red()   { printf '  \033[31mFAIL\033[0m %s\n' "$*"; ok=0; }
note()  { printf '  --   %s\n' "$*"; }

echo "Services"
for unit in mosquitto txori-kantua txori-sensors txori-ingest txori-api txori-health caddy grafana-server; do
  if systemctl is-active --quiet "$unit"; then green "$unit"; else red "$unit ($(systemctl is-active "$unit"))"; fi
done
if systemctl is-active --quiet txori-inference; then
  green "txori-inference (listening)"
else
  note "txori-inference stopped: listening is off (press the button to start it)"
fi
systemctl is-active --quiet txori-backup.timer && green "txori-backup.timer" || red "txori-backup.timer"
[ -e /boot/firmware/TXORI_DISABLED ] && red "kill switch /boot/firmware/TXORI_DISABLED present"

echo "Web"
code() { curl -s -o /dev/null -m 5 -w '%{http_code}' "$1"; }
[ "$(code http://127.0.0.1/)" = 200 ] && green "public page http://$HOST/" || red "public page (Caddy)"
[ "$(code http://127.0.0.1:8080/api/v1/health)" = 200 ] && green "API /api/v1/health" || red "API /api/v1/health"
[ "$(code http://127.0.0.1:3000/api/health)" = 200 ] && green "Grafana http://$HOST:3000/" || red "Grafana"

echo "Data"
if [ -r "$DB" ]; then
  now=$(date +%s)
  last_env=$(sqlite3 -readonly "$DB" "select max(observed_at_ms)/1000 from environment_readings" 2>/dev/null)
  last_det=$(sqlite3 -readonly "$DB" "select max(observed_at_ms)/1000 from detections" 2>/dev/null)
  if [ -n "$last_env" ] && [ $(( now - last_env )) -lt 120 ]; then
    green "last sensor reading $(( now - last_env )) s ago"
  else
    red "no sensor reading in the last 2 minutes"
  fi
  if [ -n "$last_det" ]; then
    note "last detection $(date -d "@$last_det" '+%F %T'), $(sqlite3 -readonly "$DB" 'select count(*) from detections') in total"
  else
    note "no detections yet"
  fi
else
  note "database not readable as $(id -un): run with sudo to see the data rows"
fi

echo
[ "$ok" -eq 1 ] && echo "Station OK" || echo "Something is wrong: make logs"
[ "$ok" -eq 1 ]
