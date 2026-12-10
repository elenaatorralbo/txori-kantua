# Installation and operations guide (issue #30)

One path from an empty Raspberry Pi to a running station, with the
configuration, the checks and what to do when something fails. Each step
links the detailed document and says **whether it has been done on the real
Pi**.

> **Status.** Written from the repository and the evidence in
> [docs/evidence](evidence/README.md). The guided installation by a second
> member has **not** been done; record it with
> [the template](templates/issue-30-guided-install.md). The systemd units for
> ingest, API, sensor publisher and daily backup are in `deploy/systemd/` and
> are installed with `install_services.sh`
> ([#29](https://github.com/elenaatorralbo/txori-kantua/issues/29)). None of
> them, nor the inference unit, has been installed on the Pi yet, and the
> two-reboot recovery test is pending.

## Tested versions

Only what a dated report records. Anything else is "not recorded".

| Component | Version | Source |
|---|---|---|
| Board, OS | Raspberry Pi 5 Model B Rev 1.0; Debian GNU/Linux 13 (trixie), aarch64, kernel 6.18.60+rpt-rpi-2712 | [sensor baseline, 17/11](evidence/2026-11-17-issue-4-baseline.md) |
| Python | 3.13.5 on the Pi; CI runs 3.11 and 3.13 | same report; `.github/workflows/tests.yml` |
| Mosquitto, paho-mqtt, Flask | 2.0.21, 2.2.0, 3.1.3 (broker extracted to a temporary directory, not installed as a service) | [pipeline verification, 17/11](evidence/2026-11-17-pipeline/validation.md) |
| Pinned Python dependencies | Not recorded: the lock file that `install_app.sh --freeze` writes does not exist yet | [provisioning](provisioning.md), step 5 |
| Grafana and SQLite data source | Not recorded | [#21](https://github.com/elenaatorralbo/txori-kantua/issues/21) |
| BirdNET model and runtime on the Pi | Not recorded | [#8](https://github.com/elenaatorralbo/txori-kantua/issues/8) |

## Wiring

Power off the Pi before touching any Grove cable
([session guide](sprint1-hardware-session.md)).

| Device | Connection | Evidence |
|---|---|---|
| Grove BME280 (temperature, humidity, pressure) | I2C bus 1, address `0x76` | Read on the Pi, [17/11](evidence/2026-11-17-issue-4-baseline.md) |
| Grove light sensor | Base Hat analogue port A0; value is **raw** 0..1000, not lux | Same report |
| DHT11 | GPIO 5 (BCM); cross-check only, fails under CPU load | Same report and [CPU-load run](evidence/2026-11-17-issue-4-cpu-load.md) |
| Grove LCD 16×2 (JHD1802) | I2C bus 1 | Operator observation only; backlight switch-off not possible with the installed driver ([pipeline integration](pipeline-integration.md)) |
| PIR | Base Hat D16 | Reported by the operator; cycles not measured |
| Touch | Not connected | — |
| USB microphone | USB; appears as `USB Advanced Audio Device` | Device seen; capture windows not recorded ([audio capture](audio-capture.md)) |

## Installation order

| # | Step | Commands | Done on the Pi? |
|---|---|---|---|
| 1 | Base system, user `txori`, virtual environment | `sudo deploy/provision/provision.sh` ([provisioning](provisioning.md)) | Script not run as written; no report for #2 |
| 2 | Application into `/opt/txori-kantua` | `sudo deploy/provision/install_app.sh --with-dev`, then the tests | Suite ran on the Pi from a source copy on 17/11 (524 passed, 10 skipped), not through this script |
| 3 | Privacy safeguards (zram-only swap, no core dumps) | [privacy](privacy.md), verification procedure, step 0 | No |
| 4 | Broker with ACL and one credential per service | `sudo deploy/mosquitto/setup_broker.sh` and `sudo deploy/mosquitto/check_broker.sh` ([broker](broker.md)) | No: only an isolated temporary broker was used |
| 5 | Sensor/LCD station service with bounded recovery | `deploy/provision/install_station.py` ([recovery](raspberry-recovery.md)) | Yes, [12/11](evidence/2026-11-12-recovery/validation.md) |
| 6 | Health monitor and journal rotation | [health monitoring](health-monitoring.md), installation | Monitor run by hand on the Pi; unit not installed |
| 7 | Ingest, API, daily backup and health monitor; optionally sensor publisher and inference | `sudo deploy/systemd/install_services.sh [--with-sensors] [--with-inference]` (see *Services*) | No: units not installed on the Pi yet |
| 8 | Grafana, SQLite data source and dashboard | [Grafana provisioning](pipeline-integration.md) | No |

Layout ([ADR 0005](adr/0005-deployment.md)): every unit of step 7 runs from
`/opt/txori-kantua/venv` and `/opt/txori-kantua/app`, like the health unit.
The legacy station of step 5 still uses `/opt/txori-kantua/src` and the system
Python, and `install_station.py` refuses to run when `/opt/txori-kantua`
already exists: on a clean Pi do step 5 first if you want the station, then
steps 1–2. The station and the sensor publisher read the same I2C bus, so
they never run together: `--with-sensors` disables the station. Until the LCD
has a verified backlight adapter (#22), that also means the LCD stays off.

### Services

| Unit | Runs | Installed by default |
|---|---|---|
| `txori-ingest.service` | MQTT → SQLite, the only writer | Yes |
| `txori-api.service` | Read API on `127.0.0.1:8080` | Yes |
| `txori-backup.timer` | `txori-storage backup` every day at 03:30, 7 copies kept | Yes |
| `txori-health.service` | Health monitor, also watching ingest and API | Yes |
| `txori-sensors.service` | BME280 and light publisher; conflicts with the station | `--with-sensors` |
| `txori-inference.service` | Microphone → BirdNET → MQTT | `--with-inference` |

`--dry-run` shows every command first; `--uninstall` removes these units and
keeps the data and credentials. After each reboot, without touching anything,
run `deploy/systemd/check_recovery.sh --wait 300`: it must end in RECOVERED.

## Configuration

Read from the environment; never written in Git or on a command line.

| Variable | Used by | Default | Meaning |
|---|---|---|---|
| `TXORI_STATION_ID` | every MQTT service | none (the health monitor falls back to `station-01`) | Station identifier in topics and events; must be the same everywhere |
| `TXORI_MQTT_HOST`, `TXORI_MQTT_PORT` | every MQTT service | `127.0.0.1`, `1883` | Broker address; the broker listens on loopback only |
| `TXORI_MQTT_USERNAME`, `TXORI_MQTT_PASSWORD` | every MQTT service | user = service name, no password | Credential of that service, from `/etc/txori-kantua/mqtt/<service>.env` |
| `TXORI_DATABASE` | ingest, API, `txori-storage` | `/var/lib/txori-kantua/events.sqlite` | Event database. Only ingest writes it |
| `TXORI_MIN_FREE_BYTES` | ingest | `2147483648` (2 GiB) | Below this free space, environment and health events are not stored ([resilience](resilience.md)) |
| `TXORI_API_HOST`, `TXORI_API_PORT` | API | `127.0.0.1`, `8080` | Listening address of the read API |
| `TXORI_LOG_LEVEL` | API | `INFO` | Log level |
| `TXORI_CONTRACTS_DIR` | every process that validates events | contracts of the checkout | Directory with the MQTT JSON Schemas when running from an installed copy |
| `TXORI_DHT_PIN` | station service | set to `5` in the unit | GPIO of the DHT11 |
| `TXORI_AUDIO_DEVICE` | inference | first USB capture card | ALSA capture device, e.g. `hw:2,0` ([audio pipeline](audio-pipeline.md)) |
| `TXORI_BIRDNET_MODEL_DIR` | inference, optional BirdNET tests | `/opt/txori-kantua/models/birdnet-v2.4` | Directory with the BirdNET V2.4 model files |
| `TXORI_BIRDNET_PRECISION`, `TXORI_BIRDNET_THREADS` | inference | `fp32`, `1` | Model precision and inference threads; set from the Pi benchmark of #8 |
| `TXORI_FILTER_CONFIG` | inference | `bizkaia.json` shipped with the package | Reviewed seasonal/area/confidence filter ([audio pipeline](audio-pipeline.md)) |

The other `TXORI_*` names in `deploy/` (`TXORI_HOME`, `TXORI_DATA_DIR`,
`TXORI_CONFIG_DIR`, `TXORI_USER`, `TXORI_TIMEZONE`, `TXORI_SSH_USER`) only
change where the provisioning scripts install things. `TXORI_BROKER_TESTS`,
`TXORI_BROKER_RESTART_CMD` and `TXORI_BIRDNET_MODEL_DIR` enable optional tests.

| Path | Content |
|---|---|
| `/opt/txori-kantua` | Code and virtual environment |
| `/var/lib/txori-kantua/events.sqlite` | Events and daily summaries; `backups/` next to it |
| `/etc/txori-kantua/mqtt/<service>.env` | One MQTT credential per service, `root:txori`, `0640` |
| `/etc/mosquitto/txori-kantua.acl`, `.passwd`, `conf.d/txori-kantua.conf` | Broker configuration |
| `/boot/firmware/TXORI_DISABLED` | If present, no Txori unit starts |

## Running the services

With the credential of each service loaded in its own shell
(`set -a; . /etc/txori-kantua/mqtt/<service>.env; set +a`, as a user allowed to
read it):

```sh
export TXORI_STATION_ID=station-01
python -m txori_kantua.ingest                    # as user ingest: MQTT -> SQLite
python -m txori_kantua.environment.publisher     # as user sensors: four channels every 30 s
python -m txori_kantua.health.monitor --interval 30   # health events on stdout (add --mqtt to publish them, #24)
txori-api                                        # read API on 127.0.0.1:8080
```

The sensors publisher and the station service share the I2C bus: stop
`txori-kantua.service` before starting the publisher by hand.

## Interfaces

| Interface | Reference | Notes |
|---|---|---|
| MQTT topics and payloads | [mqtt.md](mqtt.md); schemas in `contracts/mqtt/detection.schema.json` and siblings | If the document and the schemas disagree, the schemas win |
| Broker permissions | `deploy/mosquitto/acl`, [broker.md](broker.md) | User name = service name |
| REST API | [api.md](api.md); `contracts/openapi.yaml` | Read-only, loopback by default, no authentication: do not expose it outside the Pi |
| Dashboard queries | `dashboards/queries.sql`, `dashboards/txori*.json` | Grafana opens the database read-only (ADR 0004) |
| Privacy rules | [privacy.md](privacy.md), ADR 0006 | No audio on disk, in MQTT, in the API or in logs |

## Checks and diagnosis

| Question | Command | Healthy answer |
|---|---|---|
| Is the software intact? | `python -m pytest` in the installed copy | No failures; skips only for broker, model or hardware |
| Is the broker up and closed to anonymous clients? | `sudo deploy/mosquitto/check_broker.sh; echo $?` | `0` (1 not active, 2 credential/delivery, 3 accepts anonymous) |
| Is the station service running? | `systemctl status txori-kantua --no-pager` | `active (running)` |
| Are the Txori units running? | `systemctl list-units 'txori-*' --all` | ingest, API and health `active (running)`; backup timer `active (waiting)` |
| Why did it stop? | `journalctl -u txori-kantua -n 60 --no-pager` | — |
| Is the API reading the database? | `curl -s http://127.0.0.1:8080/api/v1/health` | `"status":"ok"`; 503 means the database is missing or unreadable |
| Are events being stored? | `txori-storage stats` | Counts grow between two runs |
| Did an event reach every stage? | `python tools/verify_pipeline.py --mosquitto /usr/sbin/mosquitto --passwd /usr/bin/mosquitto_passwd` | `"result":"PASS"` (isolated broker, synthetic input) |
| Is audio leaking to disk? | `python -m txori_kantua.privacy.audit system` | No findings ([privacy](privacy.md)) |
| How much do the logs take? | `journalctl --disk-usage` | Below the 64 MiB limit of `deploy/journald/90-txori-journal.conf` |

| Symptom | Likely cause | Action |
|---|---|---|
| A sensor value shows "no data" | Sensor unplugged or failed read; the pipeline never invents a 0 | Check the wiring with the Pi powered off; `python -m txori_kantua.environment.env_check` |
| Station service in `failed` after three starts | Start limit reached | Read the journal, fix, then `sudo systemctl reset-failed txori-kantua && sudo systemctl start txori-kantua` |
| The Pi is hard to reach after boot | A service misbehaving | `sudo txori-safe-off` (installed from `deploy/provision/txori-safe-off`) or create `/boot/firmware/TXORI_DISABLED` from the SD card ([recovery](raspberry-recovery.md)) |
| A service logs `connection refused by the broker` | Missing or rotated credential | `sudo deploy/mosquitto/setup_broker.sh --rotate <service>` and restart that service |
| Events published but not stored | Ingest stopped, or the event breaks the contract (counted as `invalid`, content never logged) | Check the ingest log; validate the producer with `pytest tests/contracts` |
| API returns 503 | Database missing or not readable by the API user | Check `TXORI_DATABASE` and the permissions of the file and its `-wal`/`-shm` |
| Database damaged or deleted | — | Stop ingest and API; `txori-storage restore <backup> --force` ([backup and restore](pipeline-integration.md)) |

## Routine operations

- **Backup:** daily from `txori-backup.timer`, or by hand with
  `txori-storage backup --dir /var/lib/txori-kantua/backups --keep 7`,
  safe while ingest runs. Backups are on the same card: they do not protect
  against losing it.
- **Retention:** ingest purges by itself (30 days environment and health, 90
  days detections) after saving the daily summary of each day.
- **Rotate a credential:** `sudo deploy/mosquitto/setup_broker.sh --rotate <service>`.
- **Update the code:** pull, `sudo deploy/provision/install_app.sh`, run the
  tests, restart the services. Not rehearsed on the Pi.
- **Disable the station across reboots:** `sudo txori-safe-off`. SSH and the
  operating system keep running; undo it as described in [recovery](raspberry-recovery.md).

## Limitations

- No step of this guide has been followed end to end by a second person.
- Dependency versions are not pinned for the Pi; two installations on
  different days can differ.
- The units of #29 have not been installed on the Pi and the two-reboot
  recovery test has not been run.
- The legacy station keeps its own layout; `--with-sensors` replaces it rather
  than migrating it, and leaves the LCD off until #22 has a backlight adapter.
- Physical acceptance of microphone, LCD backlight, PIR and touch is pending;
  see the closure gates in [pipeline integration](pipeline-integration.md).
