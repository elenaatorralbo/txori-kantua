#!/usr/bin/env bash
# Installs Grafana with the SQLite data source and the Txori Kantua dashboards
# on the Raspberry Pi (issue #21), and creates the read-only demo account.
#
#   sudo deploy/grafana/install_grafana.sh        # also run by deploy/install_all.sh
#
# Idempotent. Keeps the admin password if it already exists:
#   /root/grafana-admin-password    admin password (generated here, never in Git)
#   user "demo" (role Viewer)        password in README.md: it can only look
#
# Verified on the Pi on 10/12/2026 with Grafana 13.3.2 and
# frser-sqlite-datasource 4.0.6 (docs/dashboard.md).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
PLUGIN=frser-sqlite-datasource
PLUGIN_VERSION="${TXORI_SQLITE_PLUGIN_VERSION:-4.0.6}"
DASHBOARDS=/var/lib/grafana/dashboards/txori
ADMIN_FILE=/root/grafana-admin-password
DEMO_USER=demo
DEMO_PASSWORD="${TXORI_GRAFANA_DEMO_PASSWORD:-txori-demo}"
URL=http://127.0.0.1:3000

log() { printf '[grafana] %s\n' "$*"; }
die() { printf '[grafana] ERROR: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "run with sudo"

# --- 1. package -------------------------------------------------------------------
if dpkg -s grafana >/dev/null 2>&1; then
  log "grafana already installed: $(dpkg-query -W -f '${Version}' grafana)"
else
  log "adding the Grafana APT repository"
  apt-get install -y --no-install-recommends gnupg curl ca-certificates
  install -d -m 0755 /etc/apt/keyrings
  curl -fsSL https://apt.grafana.com/gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/grafana.gpg
  echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" \
    > /etc/apt/sources.list.d/grafana.list
  apt-get update
  apt-get install -y grafana
fi

# --- 2. SQLite data source plugin ---------------------------------------------------
current="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' /var/lib/grafana/plugins/$PLUGIN/plugin.json 2>/dev/null | head -n 1)"
if [ "$current" = "$PLUGIN_VERSION" ]; then
  log "$PLUGIN $PLUGIN_VERSION already installed"
else
  log "installing $PLUGIN $PLUGIN_VERSION"
  # grafana cli needs a readable working directory (it panics in a home it cannot stat).
  (cd / && grafana cli --homepath /usr/share/grafana --pluginsDir /var/lib/grafana/plugins \
      plugins install "$PLUGIN" "$PLUGIN_VERSION")
  chown -R grafana:grafana /var/lib/grafana/plugins
fi

# --- 3. read access to the event database -------------------------------------------
# The data source opens the file read-only (mode=ro); the group gives access to
# /var/lib/txori-kantua (0750 txori:txori). Grafana never writes it (ADR 0004).
if id -nG grafana | tr ' ' '\n' | grep -qx txori; then
  log "grafana is already in group txori"
else
  usermod -aG txori grafana
  log "grafana added to group txori"
fi

# --- 4. provisioning and dashboards -----------------------------------------------
install -o root -g grafana -m 0640 "$HERE/provisioning/datasources/txori.yml" /etc/grafana/provisioning/datasources/txori.yml
install -o root -g grafana -m 0640 "$HERE/provisioning/dashboards/txori.yml" /etc/grafana/provisioning/dashboards/txori.yml
install -d -o grafana -g grafana -m 0755 "$DASHBOARDS"
for f in "$REPO"/dashboards/txori*.json; do
  install -o grafana -g grafana -m 0644 "$f" "$DASHBOARDS/"
done
log "dashboards installed: $(ls "$DASHBOARDS" | tr '\n' ' ')"

systemctl daemon-reload
systemctl enable grafana-server
systemctl restart grafana-server
for _ in $(seq 1 60); do
  curl -fs "$URL/api/health" >/dev/null 2>&1 && break
  sleep 2
done
curl -fs "$URL/api/health" >/dev/null || die "Grafana does not answer: journalctl -u grafana-server -n 50"
log "Grafana answers on :3000"

# --- 5. admin password ------------------------------------------------------------
if [ -s "$ADMIN_FILE" ] && curl -fs -u "admin:$(cat "$ADMIN_FILE")" "$URL/api/user" >/dev/null; then
  log "admin password in $ADMIN_FILE works"
else
  log "setting a new admin password in $ADMIN_FILE"
  password="$(head -c 15 /dev/urandom | base64 | tr -d '/+=' | head -c 20)"
  (cd / && runuser -u grafana -- grafana cli --homepath /usr/share/grafana --config /etc/grafana/grafana.ini \
      admin reset-admin-password "$password" \
      cfg:default.paths.data=/var/lib/grafana cfg:default.paths.logs=/var/log/grafana \
      cfg:default.paths.plugins=/var/lib/grafana/plugins) >/dev/null
  ( umask 0077; printf '%s\n' "$password" > "$ADMIN_FILE" )
  curl -fs -u "admin:$password" "$URL/api/user" >/dev/null || die "the new admin password does not work"
fi
ADMIN="admin:$(cat "$ADMIN_FILE")"

# --- 6. read-only demo account ------------------------------------------------------
# 404 while the user does not exist yet: not an error here.
id="$( { curl -fs -u "$ADMIN" "$URL/api/users/lookup?loginOrEmail=$DEMO_USER" 2>/dev/null || true; } \
      | sed -n 's/.*"id":\([0-9]*\).*/\1/p' | head -n 1)"
if [ -z "$id" ]; then
  id="$(curl -fs -u "$ADMIN" -H 'Content-Type: application/json' -X POST "$URL/api/admin/users" \
        -d "{\"name\":\"Demo (read-only)\",\"login\":\"$DEMO_USER\",\"email\":\"demo@txori.local\",\"password\":\"$DEMO_PASSWORD\"}" \
        | sed -n 's/.*"id":\([0-9]*\).*/\1/p')"
  [ -n "$id" ] || die "could not create user $DEMO_USER"
  log "user $DEMO_USER created"
elif curl -fs -u "$DEMO_USER:$DEMO_PASSWORD" "$URL/api/user" >/dev/null; then
  log "user $DEMO_USER already exists with the documented password"
else
  curl -fs -u "$ADMIN" -H 'Content-Type: application/json' -X PUT "$URL/api/admin/users/$id/password" \
    -d "{\"password\":\"$DEMO_PASSWORD\"}" >/dev/null || die "could not reset the password of $DEMO_USER"
  log "user $DEMO_USER already existed; password reset to the documented one"
fi
curl -fs -u "$ADMIN" -H 'Content-Type: application/json' -X PATCH "$URL/api/org/users/$id" \
  -d '{"role":"Viewer"}' >/dev/null || true
curl -fs -u "$DEMO_USER:$DEMO_PASSWORD" "$URL/api/search?type=dash-db" | grep -q '"uid":"txori-kantua"' \
  || die "user $DEMO_USER cannot see the Txori dashboards"
log "user $DEMO_USER (Viewer) sees the dashboards"
log "done"
