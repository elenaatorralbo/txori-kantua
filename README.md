# Txori Kantua

IoT station that brings nature closer to people through local recognition of bird songs and an interactive experience. University project on a Raspberry Pi 5; the work accounts for **65 % of the course grade**.

## Demo: links and access

With the Pi switched on and your computer on the **same network**:

| What | Link | Access |
|---|---|---|
| **Public live page** (latest bird, today's species, ES/EU/EN) | http://mprs.local/ | open |
| **Grafana dashboards** | http://mprs.local:3000/ | user **`demo`**, password **`txori-demo`** (read-only) |
| └ Overview | http://mprs.local:3000/d/txori-kantua | |
| └ Environment | http://mprs.local:3000/d/txori-environment | |
| └ Birds | http://mprs.local:3000/d/txori-birds | |
| └ Station health | http://mprs.local:3000/d/txori-health | |
| └ Daily trends | http://mprs.local:3000/d/txori-trends | |

- If `mprs.local` does not resolve, use the Pi's IP (`hostname -I` on the Pi,
  or the router's list). Networks that isolate clients, such as many corporate
  or guest Wi-Fi networks, block the access.
- **Grove button** (D26 port, GPIO27): starts and stops listening. The **LCD**
  shows whether the station is listening and the latest detection.
- The `demo` account can only view. The admin password is generated on the Pi
  and never leaves it: `sudo cat /root/grafana-admin-password`.

## Install on a Raspberry Pi: one command

On a Raspberry Pi 5 with Raspberry Pi OS Trixie 64-bit, network access and the
hardware connected ([wiring](docs/operations.md#wiring)):

```sh
git clone https://github.com/elenaatorralbo/txori-kantua.git
cd txori-kantua
make install      # 10-20 min the first time; asks for sudo
sudo reboot       # once, so that I2C and the RAM-only swap take effect
make check        # after the reboot: everything must say OK
```

From then on the station starts by itself whenever the Pi is powered, with no
login. `make install` is idempotent: run it again to update after
`git pull` (or use `make update`). It never deletes the data, the MQTT
credentials or the Grafana admin password. What it installs, step by step, is
listed in [`deploy/install_all.sh`](deploy/install_all.sh).

## Common commands

Run `make` to list them all.

| On the Pi | |
|---|---|
| `make check` | Services, public page, API, Grafana and fresh data, with OK/FAIL |
| `make urls` | Links and demo credentials |
| `make listen-on` / `make listen-off` | Start or stop listening without the button |
| `make logs` | Follow the logs of every service |
| `make status` | systemd state of every unit |
| `make restart` | Restart every station service |
| `make recovery` | Full post-reboot report ([#29](https://github.com/elenaatorralbo/txori-kantua/issues/29)) |
| `make dashboards-check` | Run every Grafana panel against the live database |
| `make hardware-test` | Microphone, I2C, GPIO, model and privacy checks |

| On a laptop | |
|---|---|
| `make dev` | Create `.venv` with the package and the test tools |
| `make test` | The test suite as CI runs it (no broker, model or hardware) |

## Actual status

**10 December 2026: the complete station runs on the Pi, installed from this
repository with `make install`. MVP acceptance ([#31](https://github.com/elenaatorralbo/txori-kantua/issues/31))
is still pending.** The three lists below are kept apart on purpose; the
detail and the evidence are in [integration status](docs/pipeline-integration.md)
and the [installation and operations guide](docs/operations.md).

### Verified on the Raspberry Pi, with a dated report

- BME280 (temperature, humidity, pressure), light sensor (raw units) and DHT11
  read on the Pi, including absent sensors and CPU load
  ([17/11](docs/evidence/2026-11-17-issue-4-baseline.md)).
- Sensor/LCD station service with bounded restarts, resource limits and an
  emergency disable flag ([12/11](docs/evidence/2026-11-12-recovery/validation.md)).
- Software suite, and an isolated Mosquitto → SQLite → API pipeline with
  **synthetic** detection metadata, including duplicates and a broker restart
  ([17/11](docs/evidence/2026-11-17-pipeline/validation.md)).

### Implemented and tested in software only

Audio windows in RAM and BirdNET adapters, seasonal/confidence filtering,
detection and environmental publishers, MQTT contracts and ACL, durable ingest
into SQLite with retention and backups, read API, daily aggregates per
Europe/Madrid day, health monitor, LCD state machine in ES/EU/EN and the
Grafana dashboard definition. CI runs the suite on Python 3.11 and 3.13 and
the broker integration on Linux. None of this is physical evidence.

### Limitations

- No end-to-end run from a real sensor to the dashboard has been recorded yet
  ([#23](https://github.com/elenaatorralbo/txori-kantua/issues/23)).
- Microphone capture, BirdNET latency/memory and recognition quality are not
  measured on the Pi.
- The LCD backlight cannot be switched off with the installed driver; PIR
  cycles are not measured and no touch sensor is connected.
- Dependency versions are pinned from the working Pi
  ([`deploy/requirements-pi.lock`](deploy/requirements-pi.lock)); recovery
  after two reboots is recorded in [#29](https://github.com/elenaatorralbo/txori-kantua/issues/29).
- Nobody other than the authors has reproduced the installation.

### Future improvements, outside the MVP

Euskalmet context and nature maps, anomaly alerts and notifications, dawn-chorus
and period comparisons ([evaluations](docs/euskalmet-leaflet-evaluation.md),
[analytics](docs/analytics-notifications-evaluation.md)); lux conversion of the
light sensor; measured audio coverage for rate-based statistics.

- [Development board](https://github.com/users/elenaatorralbo/projects/2)
- [Product Backlog](https://github.com/elenaatorralbo/txori-kantua/issues)
- [Official milestones](https://github.com/elenaatorralbo/txori-kantua/milestones)

## Planned MVP

- Capture short audio windows in memory and recognise birds locally with BirdNET.
- Publish detection events and temperature, humidity, pressure and light readings.
- Store observations and display species, trends and Raspberry Pi status.
- Turn on an LCD screen with PIR or touch, show information in ES/EU/EN and switch it off after 20 seconds of inactivity.
- Recover from reboots and connection failures with documented behaviour.

**Privacy:** do not store conversations or transmit raw audio. The system only persists detection metadata and environmental observations. See [privacy](docs/privacy.md).

```mermaid
flowchart LR
  Mic[USB microphone] --> Audio[Audio in RAM]
  Audio --> AI[Local BirdNET]
  AI --> MQ[MQTT]
  Sensors[Grove sensors] --> MQ
  MQ --> Store[Storage]
  Store --> API[Flask API]
  Store --> Dash[Grafana]
  API --> Clients[REST clients]
  MQ --> LCD[LCD control]
  Input[PIR and touch] --> LCD
```

Grafana reads the SQLite database read-only through its data source; the API is a separate read interface for programs ([ADR 0004](docs/adr/0004-visualization.md)).

## Official schedule

| Sprint | 2026 dates | Expected outcome |
|---|---|---|
| 1 — Foundations | 3–17 November | Backlog, architecture and real sensor/actuator tests |
| 2 — Working Pipeline | 17 November–3 December | Demonstration sensor → processing → storage → visualisation |
| 3 — MVP Release | 3–11 December | Integrated, tested, documented and delivered MVP |

Final demonstration: week of 14 December. The earlier five-sprint schedule is replaced by these three. Release `v1.0.0` will only be published after verifiable acceptance of the MVP.

## Technologies and decisions

Python on Raspberry Pi OS; BirdNET for inference; Mosquitto/MQTT with versioned JSON for events; SQLite as the single store (InfluxDB is not deployed, [ADR 0003](docs/adr/0003-persistence.md)); Flask/OpenAPI for reads; Grafana for dashboards; systemd for the processes. Docker is used only for the local broker test. All ADRs are still in status *Proposed*; see [technical decisions](docs/decisions.md).

## Installation

On a laptop: create a Python virtual environment, `python -m pip install -e '.[dev]'`
from this checkout and run `python -m pytest`. Tests that need a real broker,
the BirdNET model or hardware are skipped unless explicitly configured.

On the Raspberry Pi: follow the [installation and operations guide](docs/operations.md).
It gives the order of the steps, the configuration, the checks and the
diagnosis, and states for each step whether it has been done on the real Pi.

## Documentation

- [Architecture and future structure](docs/architecture.md) · [Technical decisions](docs/decisions.md) · [ADR](docs/adr/README.md)
- [MVP scope](docs/mvp-scope.md) · [Interface registry](docs/interfaces.md)
- [Installation and operations](docs/operations.md) · [Testing and CI](docs/testing.md) · [Hardware and test evidence](docs/hardware.md) · [Raspberry Pi provisioning and Python environment](docs/provisioning.md) · [USB microphone capture](docs/audio-capture.md) · [Environmental sensors](docs/environment-sensors.md) · [BirdNET feasibility](docs/birdnet-feasibility.md) · [Audio pipeline: windows, inference, filtering](docs/audio-pipeline.md) · [Recognition quality](docs/recognition-quality.md) · [Health monitoring](docs/health-monitoring.md)
- [SCRUM and responsibilities](docs/scrum.md) · [Roadmap](docs/roadmap.md) · [Indexed backlog](docs/backlog.md) · [Sprint 1 review](docs/sprint1-review.md)
- [MQTT and JSON](docs/mqtt.md) · [Mosquitto broker](docs/broker.md) · [Detection publishing](docs/detection-publishing.md) · [REST API](docs/api.md) · [Executable contracts](contracts/README.md) · [Daily aggregates](docs/daily-aggregates.md) · [Grafana dashboard](docs/dashboard.md)
- [Privacy](docs/privacy.md) · [MVP validation](docs/acceptance.md) · [Publishing a release](docs/release.md) · [Sensor-to-dashboard demonstration](docs/pipeline-demo.md)
- [GitHub and Wiki configuration](docs/github-management.md)
- [How to contribute](CONTRIBUTING.md)

The original team includes David Fernández, Javier Santamaría, Elena Torralbo and Erik Eguskiza. **Elena confirmed the group of four on 06/11/2026.** This team confirmation is kept; no documentary approval is attributed to the lecturer. Javier is identified as `javiers2004`, with access and assignment of his ten issues verified on 06/11/2026.

## Raspberry Pi recovery

For the bounded sensor/LCD service, delayed startup and emergency disable
procedure, see [Raspberry Pi recovery](docs/raspberry-recovery.md).
