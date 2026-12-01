# Health monitoring (issue #24)

`python -m txori_kantua.health.monitor` emits one
[health event](../contracts/mqtt/health.schema.json) every 30 s: CPU, used
memory, SoC temperature, free disk, uptime and the status of each station
service. Each event is validated against the contract before it leaves the
process and written to stdout (journald). With `--mqtt` it is also published
on `txori/v1/{station_id}/health` (QoS 1, retained) as the MQTT user `monitor`,
so ingest stores it in SQLite and the health panel of
[#21](https://github.com/elenaatorralbo/txori-kantua/issues/21) can read it.

> **Status.** MQTT publication is tested against the simulated broker
> (`pytest tests/health`), including storage through the ingest path. On
> 1 December 2026 the installed unit ran on the Raspberry Pi 5 with
> Mosquitto 2.0.21 and ingest: events reached `health_events` in SQLite, and
> stopping `txori-kantua.service` turned `station` into `failed` in the next
> event and back to `healthy` after starting it. No dated report yet; the
> Grafana panel is part of #21.

## MQTT publication

- Credentials come from the environment (`TXORI_MQTT_*`); the unit loads
  `/etc/txori-kantua/mqtt/monitor.env`, written by
  [`setup_broker.sh`](../deploy/mosquitto/setup_broker.sh). The ACL lets
  `monitor` write only `…/health` and its own availability.
- The broker being down does not stop the monitor. stdout keeps receiving
  every event and at most 20 events (10 minutes at 30 s) wait for the
  reconnection; older ones are dropped with a warning that carries the
  `event_id`. Health is state: the dashboard needs the recent values, not a
  backlog.
- The message is retained, so a consumer must check `observed_at` before
  showing it. The panel shows the age of the last event for that reason.
- `--once --mqtt` waits for the broker confirmation and exits with 1 when it
  does not arrive: useful as a manual check after installing.

## Fields

| Field | Source | When unknown |
|---|---|---|
| `cpu_percent` | `/proc/stat`, averaged over the interval, whole device | `null` (first sample has nothing to compare with) |
| `memory_used_bytes` | `/proc/meminfo`: `MemTotal - MemAvailable` | `null` |
| `cpu_temperature_c` | `/sys/class/thermal/thermal_zone0/temp` (SoC) | `null`, also outside -40..150 degC |
| `disk_free_bytes` | `statvfs` of `--disk-path` (where the database lives), space available to users | `null` |
| `uptime_seconds` | `/proc/uptime` | `null` |
| `services` | `systemctl show` per unit | `failed` |

These are the fields the contract already lists; this answers the open
question on health fields in [interfaces.md](interfaces.md). Throttling is not in
the contract; it is measured by the BirdNET benchmark of #8.

## Service status

| systemd | Health status |
|---|---|
| `active/running` (or `exited` for a oneshot) | `healthy` |
| `activating`, `reloading`, `deactivating` | `degraded` |
| `active`, but `NRestarts` grew since the last check | `degraded` (crash loop) |
| `inactive` (stopped), `failed`, unit not found, systemctl unavailable | `failed` |

A controlled stop (`systemctl stop`) is **not healthy**. The monitored units
are passed with `--service name=unit`. The installed unit watches
`station=txori-kantua.service` and `broker=mosquitto.service`. Capture,
inference, ingest and API are added to `ExecStart` when their units exist
([#29](https://github.com/elenaatorralbo/txori-kantua/issues/29)); a unit that
is listed but not installed shows as `failed`, so do not list them earlier.

## Thresholds

Logged as a warning (`budget exceeded`) with the `event_id` of the event.
They come from measured or decided budgets and are reviewed with the Pi
measurements of #8:

| Metric | Threshold | Origin |
|---|---|---|
| SoC temperature | >= 80 degC | ADR 0001 viability rule |
| Used memory | >= 3 GiB of 4 GiB | Leaves 1 GiB free; BirdNET peak RSS ≤ 512 MB (ADR 0001) |
| Free disk | <= 1 GiB | Degraded mode (ADR 0007, #26) |
| CPU | >= 90 % | Capture must keep pace with inference (#8 live mode) |

## Logs

- One JSON object per line on stderr: `ts`, `level`, `logger`, `msg`,
  `event_id`, `service`, `status`, `systemd`. Exceptions keep only their type
  and message. A status is logged when it **changes**, not every 30 s.
- Rotation by journald with
  [`deploy/journald/90-txori-journal.conf`](../deploy/journald/90-txori-journal.conf):
  64 MiB total, 8 MiB files, 30 days. Check with `journalctl --disk-usage`.
- The monitor never touches audio. The events contain only numbers and
  service names: no paths, credentials, IP addresses or user names.

## Installation

```sh
sudo install -m 0644 deploy/systemd/txori-health.service /etc/systemd/system/
sudo install -D -m 0644 deploy/journald/90-txori-journal.conf /etc/systemd/journald.conf.d/90-txori-journal.conf
sudo systemctl restart systemd-journald
sudo systemctl daemon-reload && sudo systemctl enable --now txori-health.service
journalctl -u txori-health -o cat -n 5
# Stored by ingest (needs the broker and ingest running):
sqlite3 'file:/var/lib/txori-kantua/events.sqlite?mode=ro' \
  "SELECT count(*), max(observed_at_ms) FROM health_events"
```

The unit runs as the system user `txori-monitor` (created by
`provision.sh`; no shell, home or groups) without capabilities, 64 MiB memory
and 5 % CPU, and can only open sockets to loopback. `systemctl show` needs no
privileges. systemd reads the credential file as root; the monitor user never
needs access to `/etc/txori-kantua`.

It is not a `DynamicUser`: on the Pi (1 December 2026) the system bus closed
the connection of the dynamic UID at `Hello`, even with `libnss-systemd`
resolving it, so every service was reported as `failed`. With a fixed user
the same unit reports the real state.

## Acceptance criteria mapping

| Criterion | Status |
|---|---|
| Panel shows resources and the last update of each service | Events reach SQLite over MQTT, on the Pi with the installed unit (1/12); the panel is part of #21 |
| Controlled stop of a service produces a non-healthy status | Implemented and tested; repeated on the Pi with the unit installed (1/12): `station` `failed` while stopped, `healthy` after start |
| Logs rotate with a documented limit, no credentials or audio | journald drop-in above; JSON logs reviewed |
