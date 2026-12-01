# Grafana dashboard (issue #21)

Five linked dashboards, `dashboards/txori*.json`, read the SQLite event
database read-only through the `frser-sqlite-datasource` data source
([ADR 0004](adr/0004-visualization.md)). They are provisioned from files, so a
fresh Grafana reproduces the same panels without clicking anything.

They work as tabs: the buttons at the top of each one (*1 · Overview*,
*2 · Environment*, *3 · Birds*, *4 · Station health*, *5 · Daily trends*) open
the others and keep the selected time range. Each starts with a short note
that says what it shows and how to read it, so a visitor does not need this
document. The overview (`txori.json`, uid `txori-kantua`) is the home page and
repeats the key panels of the sections with the same queries.

> **Status.** Verified on 30 November 2026 on a laptop: Grafana **13.0.2**
> and data source **4.0.6** in a Linux **ARM64** container, with **synthetic**
> data. Every panel query ran through Grafana and the species counts matched
> the database (results below). On 1 December 2026 it was installed on the
> Raspberry Pi with Grafana 13.3.2 and real sensor readings reached the
> panels (see *Installation on the Raspberry Pi*). The physical run of #23
> is still pending.

## Panels

| Dashboard | Panel | Unit | What "no data" looks like |
|---|---|---|---|
| 2 · Environment | Latest readings | stored unit of each channel, as a column | quality `error`/`unavailable` and an empty value |
| | Temperature | °C | break in the line |
| | Relative humidity | % | break in the line |
| | Pressure | hPa, absolute | break in the line |
| | Light (raw) | raw 0..1000, **not lux** | break in the line |
| 3 · Birds | Detections in range, Species in range | count | 0 |
| | Detections per hour by species | count per UTC hour | no bar |
| | Detections by species | count, max confidence, last detected | empty table |
| | Latest detections | time, species, confidence, `event_id` | empty table |
| 4 · Station health | Services: declared status and last update | status, time, age in s | age turns red above 120 s |
| | MQTT availability: last transition | online/offline, time | empty table |
| | CPU, SoC temperature, Memory used, Disk free | %, °C, bytes, bytes | break in the line |
| 5 · Daily trends | Detections per day | count per Europe/Madrid day | no bar for a day without data |
| | Daily temperature | °C, min/mean/max | break in the line |
| | Daily coverage | minutes and % of telemetry | no row for a day without data |

*1 · Overview* repeats Latest readings, Services, Detections and Species in
range and Temperature, with the same queries and rules.

Rules the panels follow:

- **A gap is never a zero.** Failed readings are stored as null and drawn as a
  break; a silence longer than 90 s (three missed readings) also breaks the line.
- **Counts are the stored counts.** "Detections by species" is
  `count(*)` over the `detections` view for the selected range; duplicates were
  already removed by ingest. They are observations, not individual birds.
- **Zero detections is not "no data".** A day with telemetry and no detection
  appears in *Daily coverage* with 0; a day with no event has no row and no bar.
  Telemetry coverage is not listening time ([daily aggregates](daily-aggregates.md)).
- **Health is retained state.** The service table shows the age of the last
  health event; an old one is stale, not healthy.
- The time picker applies to everything except the daily row, which always
  shows the last 30 days. Times are shown in Europe/Madrid; stored in UTC.

The service table needs the health monitor publishing over MQTT (`--mqtt`,
#24), and today's row in the daily panels needs ingest refreshing the daily
projection (#28). Without them those panels stay empty or end at yesterday;
they do not fail.

## Changing the dashboard

The JSON is generated. Edit `tools/build_dashboard.py` and run:

```sh
python tools/build_dashboard.py     # rewrites dashboards/txori*.json and dashboards/queries.sql
python -m pytest tests/test_dashboard_sql.py
```

`dashboards/queries.sql` lists every query with its rule, as ADR 0004 asks, so
the API fallback would translate known queries. A dashboard edited only in the
Grafana interface is not a deliverable; the provisioned one is not editable.

## Local preview with synthetic data

Needs Docker. Nothing here touches the Pi or real data.

```sh
python tools/seed_dashboard_demo.py runtime/preview/events.sqlite
docker compose -f deploy/grafana/docker-compose.yml up -d
# http://127.0.0.1:3000/d/txori-kantua  (read-only viewer, loopback only)
python tools/check_dashboard.py --db runtime/preview/events.sqlite
docker compose -f deploy/grafana/docker-compose.yml down
```

The seeded events belong to station `synthetic-01` and model
`synthetic-preview`, go through the real contract validation and storage code,
and include a day with the station off and a two-hour light-sensor failure so
the gaps can be seen. `runtime/` is ignored by Git.

## Installation on the Raspberry Pi

**Run on 1 December 2026** on the Raspberry Pi 5 (Debian 13, aarch64) with
Grafana **13.3.2** from the Grafana apt repository and the data source
**4.0.6**. These are the commands that worked; two differ from the plugin
documentation and are marked.

```sh
# 1. Grafana OSS from the Grafana apt repository (arm64).
sudo install -d -m 0755 /etc/apt/keyrings
curl -fsSL https://apt.grafana.com/gpg.key | sudo gpg --dearmor -o /etc/apt/keyrings/grafana.gpg
echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" \
  | sudo tee /etc/apt/sources.list.d/grafana.list
sudo apt-get update && sudo apt-get install -y grafana

# 2. The data source, pinned. grafana-cli alone fails with "Could not find
#    config defaults": give it the home path. Run as root, the plugin folder
#    ends up owned by root and Grafana cannot install its own plugins: chown it.
sudo grafana cli --homepath /usr/share/grafana --pluginsDir /var/lib/grafana/plugins \
  plugins install frser-sqlite-datasource 4.0.6
sudo chown -R grafana:grafana /var/lib/grafana/plugins

# 3. Read-only access to the database: the grafana user joins the txori group.
sudo usermod -aG txori grafana

# 4. Provisioning files and dashboard.
sudo install -m 0644 deploy/grafana/provisioning/datasources/txori.yml /etc/grafana/provisioning/datasources/
sudo install -m 0644 deploy/grafana/provisioning/dashboards/txori.yml /etc/grafana/provisioning/dashboards/
sudo install -d -o grafana -g grafana /var/lib/grafana/dashboards/txori
sudo install -o grafana -g grafana -m 0644 dashboards/txori*.json /var/lib/grafana/dashboards/txori/

# 5. Change the default admin password, start and check.
sudo grafana cli --homepath /usr/share/grafana --config /etc/grafana/grafana.ini \
  admin reset-admin-password '<new password>'
sudo systemctl enable --now grafana-server
GRAFANA_TOKEN=<viewer service-account token> \
  python tools/check_dashboard.py --db /var/lib/txori-kantua/events.sqlite
```

`check_dashboard.py` needs to view the dashboard: either anonymous viewer
access or a service-account token in `GRAFANA_TOKEN` (a Viewer service
account is enough). Keep Grafana on the local network.

Result on the Pi, with ingest, the health monitor and the sensors publisher
running against the real sensors:

- 19 panels in Grafana equal to `dashboards/txori.json`; all ran without
  error, empty ones show "No data".
- Environment panels showed the six real readings of a one-minute run
  (BME280 temperature, humidity, pressure and raw light), stored 0.02 s after
  observation; with the 30 s refresh a reading is on the panel at most about
  30 s after it is observed. The physical sensor-change run of #23 is still
  to be done.
- Service table: `station` and `broker` healthy; daily panels show today.
- `grafana-server` resident memory after loading the dashboard: about 330 MB.
- Not measured yet: the slowest panel over 30 days of data (criterion 2 s).

## Findings from the verification

- The data source plugin installs and runs on Linux ARM64 and its signature is
  valid, so no unsigned-plugin setting is needed. The alternative path of
  ADR 0004 (API through Infinity) is not needed on that ground.
- **A WAL database cannot be opened by a reader without write access unless a
  writer has it open.** With the database directory read-only and ingest not
  running, the data source fails with `unable to open database file`; as soon
  as a process holds the database open (its `-wal` and `-shm` files exist) the
  same read-only reader works. On the Pi this means the panels show a data
  source error, not stale data, while ingest is stopped. The preview snapshot
  avoids it by leaving the file in rollback-journal mode.
- The data source is provisioned with `mode=ro`, in addition to file
  permissions, so Grafana cannot write even if the permissions were wrong.
- `$__from`/`$__to` (milliseconds) are replaced inside the SQL by the plugin;
  time columns must be Unix seconds or RFC 3339 and be listed in `timeColumns`.

## Verification results (laptop, synthetic data)

`python tools/check_dashboard.py --db runtime/preview/events.sqlite`, 30/11/2026,
macOS host, colima Linux aarch64, Docker 29.5.2:

- Grafana 13.0.2; SQLite data source 4.0.6
- Panels in Grafana equal to `dashboards/txori.json`: yes (19 panels)
- All 19 panels returned without error; the time-series panels returned 718
  points for 6 hours of 30-second data.
- Species counts, dashboard against storage for the same range: equal
  (4 detections, 3 species).
- Container memory after loading the dashboard: 164.5 MiB. This is not the
  figure for the Pi.

## Acceptance criteria mapping

| Criterion of #21 | Status |
|---|---|
| A real sensor event appears on the dashboard within 60 s on the test network | Run on the Pi on 1/12: real readings stored 0.02 s after observation and returned by the panels; bound about 30 s with the 30 s refresh. To close with the timed physical changes of #23 and a dated report |
| Species panels show the same count as storage | Tested against the schema with duplicates (`pytest tests/test_dashboard_sql.py`) and through a live Grafana with synthetic data. To repeat on the Pi with `check_dashboard.py` |
| All channels show their unit and the imported dashboard reproduces the panels | Units tested per panel; provisioning from files reproduced all 19 panels in a clean Grafana. To repeat on the Pi |
