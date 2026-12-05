# Pipeline integration — 17 November 2026

[Verification evidence](evidence/2026-11-17-pipeline/validation.md).

This integration branch combines the existing MQTT implementation and the open
health/daily-aggregate PRs. It does not replace their independent review. No
release or physical acceptance is implied by a passing software test.

## Implemented connections

- `environment.publisher`: BME280 temperature/humidity/pressure and Grove A0
  light, every 30 seconds by default. Light is raw 0..1000. A failed channel is
  null/unavailable. BME280 is selected explicitly because existing #4 evidence
  records DHT11 failures under CPU load; it never silently substitutes devices.
- `ingest`: persistent MQTT session, manual QoS 1 acknowledgement **after** SQLite
  commit, bounded queue (1,000 metadata events), exponential storage retry.
  Invalid messages are counted without saving or logging their contents.
- `storage`: WAL, global event UUID identity, indexed UTC milliseconds, read-only
  readers, SQL views for dashboards, consistent `VACUUM INTO` backup. Reusing an
  ID for different content is rejected rather than rewriting the observation.
- `api.create_app(path)`: `/api/v1/health`, `/detections`, `/environment`, and
  `/summaries/daily`. UTC half-open intervals, 31-day raw query cap, 500-row page
  cap, query-bound cursors, 92-day aggregate cap; unavailable storage returns 503.
- `audio.pipeline`: bounded queue of two 3-second mono 48 kHz S16_LE windows,
  oldest-drop policy and wiping, stable detection IDs, model-error counters
  separate from empty windows. `audio.service` (`txori-inference`) runs it with
  continuous capture; see [audio-pipeline.md](audio-pipeline.md).
- `audio.filtering`: explicit reviewed region/month allowlists and inclusive
  score threshold. Missing context fails closed. No real regional catalogue or
  quality calibration is asserted; confidence remains a model score.
- `display`: PIR/touch state integration, ES/EU/EN messages and scientific-name
  fallback, stale/out-of-order detection handling, 20-second logical timeout.
  It requires a hardware adapter capable of switching the actual backlight.

## Reproduce software verification

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest
# Linux; broker binaries installed but no production configuration required:
.venv/bin/python tools/verify_pipeline.py \
  --mosquitto /usr/sbin/mosquitto --passwd /usr/bin/mosquitto_passwd
```

The integration verifier generates temporary passwords, starts a broker on a
random loopback port, runs the live ACL tests and uses **synthetic detection
metadata**. It sends the same event three times to two independent consumers,
checks one SQLite record through the API, restarts the broker and checks recovery.
Its temporary credentials, database and log are removed when it exits.

The workflow runs software tests on Python 3.11 and 3.13 and the isolated broker
integration on Linux. Hardware/model acceptance remains separate.

## Running services from a checkout

Configure Mosquitto following [broker.md](broker.md). Each process loads only its
own external credential file; do not paste secrets into commands, Git or logs.
`TXORI_STATION_ID` must match across services. `TXORI_DATABASE` points to an
existing writable directory owned by the ingest user. The API account needs
read access to the database and WAL files; it never creates a missing database.

```bash
# Ingest, with its own MQTT environment already loaded:
TXORI_STATION_ID=station-01 TXORI_DATABASE=/var/lib/txori-kantua/events.sqlite \
  python -m txori_kantua.ingest
# Sensors, with the sensors credential loaded, after confirming the wiring:
TXORI_STATION_ID=station-01 python -m txori_kantua.environment.publisher
# Local development API (Flask's server is not the production deployment):
flask --app 'txori_kantua.api:create_app("/var/lib/txori-kantua/events.sqlite")' \
  run --host 127.0.0.1 --port 5000
# Production API: waitress, loopback only unless TXORI_API_HOST says otherwise:
TXORI_DATABASE=/var/lib/txori-kantua/events.sqlite txori-api   # port TXORI_API_PORT, default 8080
```

The API rejects unknown query parameters with a 400 instead of ignoring them,
returns the error `request_id` also in the `X-Request-Id` header and the log,
and sends `Cache-Control: no-store`.

### Backup and restore

`txori-storage` works on `TXORI_DATABASE` (or `--db`):

```bash
txori-storage backup --dir /var/lib/txori-kantua/backups --keep 7   # safe while ingest runs
txori-storage verify /var/lib/txori-kantua/backups/txori-YYYYMMDDTHHMMSSZ.sqlite
txori-storage stats
# Ingest and API STOPPED:
txori-storage restore /var/lib/txori-kantua/backups/txori-YYYYMMDDTHHMMSSZ.sqlite --force
```

- `backup` takes a `VACUUM INTO` snapshot through its own read-only connection,
  runs `integrity_check` on it and only then rotates the oldest copies, so a
  faulty backup never replaces a good one.
- `verify` checks integrity and that the file is an event database, and prints
  its row counts.
- `restore` verifies the backup first, moves the live database aside as
  `events.sqlite.before-restore` instead of deleting it, drops the old `-wal`
  and `-shm` files and checks that the restored row counts match the backup.
  Without `--force` it refuses to replace an existing database.

Backups stay on the same card as the database: they protect against corruption
or deletion, not against losing the card.

## Retention and failure behaviour

Every minute ingest performs bounded maintenance: at most one expired day's
projection and up to 1,000 deletions per event kind. Retention follows the
30-day environment/health and 90-day detection/availability proposal. A daily
projection must exist before raw deletion. A day becomes sealed on first purge;
late corrections to a sealed day are rejected explicitly, preserving historical
summaries. Rebuilding such a day requires the archived raw data offline. This is
an explicit limitation pending agreement on historical correction policy.

Raw metadata remains immutable within retention. A retry retains event ID and
observation time. Storage errors hold the current message without acknowledging
it; the network queue remains bounded. A full queue requests reconnection after
room becomes available so the persistent broker session can redeliver. Broker
queue limits still imply possible loss after a sufficiently long outage; this
is not an unlimited durable delivery guarantee. Below `TXORI_MIN_FREE_BYTES`
of free space ingest stops storing environment and health events and keeps
detections ([resilience](resilience.md)). The 60-second outage runs in CI; the
physical tests on the Pi and the resource-budget measurements remain open (#26).

Daily coverage currently counts minutes with **any** station event. That does
not prove that audio capture/inference ran for those minutes. Zero detections
must not be described as ecological absence; inference-specific coverage remains
necessary before rate-based analysis. No mixed raw/lux series should be aggregated
as one unit without a documented migration.

## Physical observations in this session

- SSH accessible, station service initially active, then stopped by Elena for
  validation. USB capture device appears as `USB Advanced Audio Device`.
- Elena confirmed two full LCD rows and `Herrerillo comun` / `Cyanistes caerul`
  after commands through the installed JHD1802 driver. This is operator evidence,
  **not a substitute for the required photograph/video**.
- The installed JHD1802 `_backlight_on` method is `pass`. Software timeout alone
  cannot establish physical backlight shutdown. Screen model/controller needs
  identification before choosing a compatible implementation.
- Elena identifies PIR on D16; no touch sensor is connected. Ten observed cycles,
  polarities, stabilization and fault behaviour remain unverified.
- `/dev/zram0` has `/dev/loop0` backing `/var/swap`. No microphone capture was
  started while that disk-writeback path remained active. Temporary `swapoff`
  alone would not establish persistence-safe configuration after reboot.

## Issue closure gates

| Issues | Current result / outstanding criterion |
|---|---|
| #13, #18 | Inference events now feed MQTT without rebuilding identity; local real-broker harness covers SQLite/API and LCD logic. Raspberry installation and real-model/hardware validation remain pending |
| #19, #20 | Storage/API implemented and contract, restart, backup and error tests pass; review/integration pending |
| #14 | Four-channel publisher implemented; real 30-minute publication run pending |
| #15–17 | Pooled capture windows with reconnection, the `txori-inference` service and the reviewed seasonal filter configuration implemented ([audio-pipeline.md](audio-pipeline.md)); corpus and 30-minute runs done on a laptop; the same runs on the Pi pending |
| #22 | State machine tested; backlight adapter, touch hardware and reviewed names pending |
| #24, #28 | Existing PR implementations included and review corrections applied (installed venv path, unknown analyzed-audio coverage); deployed health panel/trend dashboard pending |
| #26, #27 | Retry, queue limits, real broker tests and CI definition added; full fault matrix/hosted CI pending |
| #1, #3–8, #11 | Operator evidence/measurements still required; physical constraints above apply |
| #12 | Team capacity and Sprint review require actual team input |
| #21, #23 | Grafana installation/import and end-to-end physical demonstration pending |
| #25 | At least 30 authorized labelled windows and measured quality still required |
| #29, #30 | Deployment, two reboot checks and second-member reproduction pending |
| #31, #32 | 60-minute acceptance, rehearsal and reviewed stable main required; no release created |
| #34 | PR #56 research included with the requested listening-coverage correction; needs review/integration |

No issue is closed merely because a branch contains partial implementation.

## Grafana provisioning (#21)

`dashboards/txori*.json` and `deploy/grafana/provisioning/` provision the SQLite
data source read-only and five linked dashboards (overview, environment, birds,
station health and daily trends). Panels, rules, local preview, installation steps and
verification results are in [dashboard.md](dashboard.md). Ingest refreshes the
projection of the current day every minute (see [daily aggregates](daily-aggregates.md)),
so the daily panels also cover today.

Verified on a laptop with Grafana 13.0.2 and the SQLite data source 4.0.6 on
Linux ARM64 and **synthetic** data: all panels run and the species counts equal
storage. Installation on the Raspberry Pi, resource consumption there and the
timing of a real sensor event are **not yet verified**. Do not treat this as
completing #21 or the #23 demonstration.

## Sprint 2 follow-up (25 November)

Environmental publication supports bounded runs with PUBACK/quality counters.
The `lcd_station` runner integrates MQTT and GPIO.
Physical backlight control and acceptance remain pending.
