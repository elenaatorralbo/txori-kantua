#!/usr/bin/env bash
# Checks that the flow came back after a reboot, without intervention (issue #29).
#
#   deploy/systemd/check_recovery.sh               # Markdown report on stdout
#   deploy/systemd/check_recovery.sh --wait 300    # wait up to 300 s for a new event
#
# Run it after each reboot of the acceptance test WITHOUT touching anything
# first: if something has to be fixed for it to pass, the test failed.
# Read-only. sudo is only needed to read other users' journal.
#
# Exit code 0 when every enabled Txori unit is active, the API answers and a
# new event was stored after boot; 1 otherwise.
set -u

WAIT=120
API="http://${TXORI_API_HOST:-127.0.0.1}:${TXORI_API_PORT:-8080}/api/v1"
DB="${TXORI_DATABASE:-/var/lib/txori-kantua/events.sqlite}"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --wait) WAIT="${2:?missing value}"; shift 2 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

ok=1
row() { printf '| %s | %s |\n' "$1" "$2"; }
boot_epoch="$(date -d "$(uptime -s 2>/dev/null)" +%s 2>/dev/null || echo 0)"
last_received() {
  sqlite3 "file:$DB?mode=ro" "SELECT max(m) FROM (
      SELECT max(received_at_ms) AS m FROM events
      UNION ALL SELECT max(received_at_ms) FROM availability_transitions);" 2>/dev/null
}

echo "# Recovery check after reboot"
echo
echo "- **Date (UTC):** $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "- **System boot:** $(uptime -s 2>/dev/null || echo unknown)"
echo "- **Installed commit:** $(cat /opt/txori-kantua/app/COMMIT 2>/dev/null || echo unknown)"
echo "- **Run by:** _fill in_ · **Reboot number:** _1 or 2_ · **Manual intervention before this check:** _none_"
echo
echo "## Units"
echo
echo "| Unit | State |"
echo "|---|---|"
units="mosquitto.service $(systemctl list-unit-files 'txori-*' --state=enabled --no-legend 2>/dev/null | awk '{print $1}')"
for unit in $units; do
  state="$(systemctl is-active "$unit" 2>/dev/null)"
  user="$(systemctl show -p User --value "$unit" 2>/dev/null)"
  row "$unit" "${state:-unknown}${user:+ (user: $user)}"
  case "$unit" in
    # A timer is "active" while waiting; a oneshot service is "inactive" between runs.
    txori-backup.service|txori-species-media.service) ;;
    *) [ "$state" = "active" ] || ok=0 ;;
  esac
done
if [ -e /boot/firmware/TXORI_DISABLED ]; then
  row "Kill switch" "PRESENT: /boot/firmware/TXORI_DISABLED keeps every Txori unit stopped"
  ok=0
fi

echo
echo "## Data flow"
echo
echo "| Check | Result |"
echo "|---|---|"
row "Clock synchronised" "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo unknown)"
health="$(curl -s -o /dev/null -w '%{http_code}' "$API/health" 2>/dev/null || echo 000)"
row "API /health" "HTTP $health"
[ "$health" = "200" ] || ok=0

new_event="no"
deadline=$(( $(date +%s) + WAIT ))
while :; do
  last="$(last_received)"
  if [ -n "$last" ] && [ "$(( last / 1000 ))" -gt "$boot_epoch" ]; then
    new_event="yes, $(date -u -d "@$(( last / 1000 ))" +%Y-%m-%dT%H:%M:%SZ)"
    break
  fi
  [ "$(date +%s)" -ge "$deadline" ] && break
  sleep 5
done
row "Event stored after boot" "$new_event"
[ "${new_event%%,*}" = "yes" ] || ok=0
row "Rows per table" "$(/opt/txori-kantua/venv/bin/txori-storage stats --db "$DB" 2>/dev/null || echo 'not available')"
row "Ingest restarts since boot" "$(systemctl show -p NRestarts --value txori-ingest.service 2>/dev/null)"

echo
echo "## Errors in the journal since boot"
echo
echo '```text'
journalctl -b -p err -u 'txori-*' -u mosquitto --no-pager -n 20 2>/dev/null || echo "journal not available (run with sudo)"
echo '```'
echo
if [ "$ok" -eq 1 ]; then
  echo "**Result: RECOVERED** without intervention."
  exit 0
fi
echo "**Result: FAIL.** Review the rows above."
exit 1
