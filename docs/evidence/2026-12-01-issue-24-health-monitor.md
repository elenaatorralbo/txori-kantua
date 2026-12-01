# Issue #24 — health monitor installed on the Raspberry Pi

- **Date (UTC):** 2026-12-01, 17:14–18:45
- **Run by:** Erik Eguskiza (eeguskiza), over SSH
- **Reviewed by:** _fill in_
- **Issue / PR:** #24 / #63, #71 (installed unit and fixes)
- **Commit:** `main` at 36ca257 plus the fixes of #71 (f79a457) and #72 (66fc27c), installed with `deploy/provision/install_app.sh`
- **Hardware:** Raspberry Pi 5 Model B Rev 1.0; Debian GNU/Linux 13 (trixie); aarch64; kernel 6.18.60+rpt-rpi-2712
- **Relevant versions:** Python 3.13.5; Mosquitto 2.0.21 (Debian package); paho-mqtt 2.2.0; Grafana 13.3.2 with `frser-sqlite-datasource` 4.0.6
- **Procedure:** [health-monitoring.md](../health-monitoring.md), *Installation*: `txori-health.service` installed and enabled with `--mqtt`, the journald drop-in of `deploy/journald/`, the broker of `setup_broker.sh` and ingest running
- **Expected result:** the three acceptance criteria of #24 (below)
- **Observed result:** all three met on the Pi; see each section
- **Limitations and pending tests:** see the last section

## 1. Panel shows resources and the last update of each service

The unit publishes one health event every 30 s on `txori/v1/station-01/health`;
ingest stores it and Grafana reads it. Last event of the run, as written to the
journal by the monitor:

```json
{"schema_version":"1.0","event_id":"7083a076-b254-4887-b07c-853720f9e6e2","station_id":"station-01","observed_at":"2026-12-01T18:41:53.448Z","cpu_percent":0.6,"memory_used_bytes":911949824,"cpu_temperature_c":50.1,"disk_free_bytes":17998123008,"uptime_seconds":1808,"services":{"station":"failed","broker":"healthy"}}
```

`python tools/check_dashboard.py --hours 6` against the Grafana of the Pi,
2026-12-01T18:41:55Z (health panels):

| Panel | Unit | Rows | Result |
|---|---|---|---|
| Services: declared status and last update | per column | 2 | ok |
| MQTT availability: last transition | per column | 4 | ok |
| CPU | percent | 151 | ok |
| SoC temperature | celsius | 151 | ok |
| Memory used | bytes | 151 | ok |
| Disk free | bytes | 151 | ok |

The services panel lists `station` and `broker` with their status, the time of
the last health event and its age in seconds (red above 120 s).

## 2. A controlled stop of a service produces a non-healthy status

`txori-kantua.service` was stopped with `systemctl stop` (journal of the unit)
while the monitor was running. Health events of the monitor around the stop:

| Time (UTC) | What happened | `station` in the health event |
|---|---|---|
| 18:37:51.055 | — | `healthy` (event f180a8ca) |
| 18:38:05.830 | `systemd: Stopped txori-kantua.service` | — |
| 18:38:21.449 | next event; warning `service station is failed` logged with the same `event_id` | **`failed`** (event d194ee2d) |
| 18:38:51 → 18:43:24 | service still stopped | `failed` in every event |
| 18:43:33.483 | `systemd: Started txori-kantua.service` | — |
| 18:43:54.551 | next event; `service station is healthy` logged with the same `event_id` | **`healthy`** (event fef21c5b) |
| 18:44:24.755 | — | `healthy` (event a9f13888) |

The non-healthy status appeared in the first event after the stop (16 s
later) and cleared in the first event after the start (21 s later). `broker`
stayed `healthy` throughout.

## 3. Logs rotate with a documented limit and contain no credentials or audio

- Drop-in installed in `/etc/systemd/journald.conf.d/90-txori-journal.conf`:
  `SystemMaxUse=64M`, `SystemKeepFree=1G`, `SystemMaxFileSize=8M`,
  `MaxRetentionSec=30day`, `MaxFileSec=1week`. `journalctl --disk-usage`: 8 MB.
- Searched the journal of `txori-health` for `password` or
  `TXORI_MQTT_PASSWORD`: **0** lines. Searched `txori-health`, `txori-ingest`
  and `mosquitto` for 64-character hexadecimal strings (the shape of the
  generated MQTT passwords): **0** lines.
- The monitor logs only JSON lines with the fields of the event; no process on
  the Pi captured audio during the run (inference is not installed).

## Problems found and fixed during the run

- `DynamicUser=yes`: the system bus closed the connection of the dynamic UID,
  so `systemctl show` failed and every service was reported as `failed`. The
  unit now runs as the fixed user `txori-monitor` (#71).
- Mosquitto did not start because the drop-in repeated `persistence_location`
  (#71).

## Limitations and pending tests

- The journal is not persistent across reboots, so the traces above cover the
  current boot only.
- Only `station` and `broker` are monitored: ingest, API and inference have no
  repository units yet (#29) and are not listed, as documented.
