# Txori Kantua

IoT station that brings nature closer to people through local recognition of bird songs and an interactive experience. University project on a Raspberry Pi 5; the work accounts for **65 % of the course grade**.

## Actual status

**Implementation and integration in progress, 17 November 2026.** Capture,
BirdNET adapters, environmental drivers, MQTT contracts/transport, SQLite ingest,
read API, daily aggregates and display logic are implemented. Tests distinguish
synthetic metadata from physical observations. An isolated Mosquitto/SQLite/API
pipeline has been verified on the Pi; the complete station is not yet deployed
or accepted. Hardware gaps, model measurements and review still block the MVP.
See [integration status and evidence](docs/pipeline-integration.md).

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

Grafana will query storage through its data source; the API offers another read interface. It is not assumed that Grafana consumes Flask directly. The final choice is recorded in an ADR.

## Official schedule

| Sprint | 2026 dates | Expected outcome |
|---|---|---|
| 1 — Foundations | 3–17 November | Backlog, architecture and real sensor/actuator tests |
| 2 — Working Pipeline | 17 November–3 December | Demonstration sensor → processing → storage → visualisation |
| 3 — MVP Release | 3–11 December | Integrated, tested, documented and delivered MVP |

Final demonstration: week of 14 December. The earlier five-sprint schedule is replaced by these three. Release `v1.0.0` will only be published after verifiable acceptance of the MVP.

## Technologies and decisions

Python and Raspberry Pi OS as the proposed base; BirdNET for inference; Mosquitto/MQTT and JSON for events; Flask/OpenAPI for reads; InfluxDB and Grafana for series and dashboards. SQLite will be evaluated for events and idempotency. Docker will only be used where it simplifies deployment and is validated on ARM64. Euskalmet and the other extensions are outside the MVP.

## Planned installation

Use a Python virtual environment and install `python -m pip install -e '.[dev]'`
from this checkout. Run `python -m pytest` for the software suite. Tests requiring
a real broker or BirdNET model are skipped unless explicitly configured.
[Pipeline instructions](docs/pipeline-integration.md) cover MQTT ingest, sensor
publication and the read-only API. Existing bounded sensor/LCD recovery remains
in [the recovery guide](docs/raspberry-recovery.md). Neither procedure establishes
full MVP acceptance.

## Documentation

- [Architecture and future structure](docs/architecture.md) · [Technical decisions](docs/decisions.md) · [ADR](docs/adr/README.md)
- [MVP scope](docs/mvp-scope.md) · [Interface registry](docs/interfaces.md)
- [Hardware and test evidence](docs/hardware.md) · [Raspberry Pi provisioning and Python environment](docs/provisioning.md) · [USB microphone capture](docs/audio-capture.md) · [Environmental sensors](docs/environment-sensors.md) · [BirdNET feasibility](docs/birdnet-feasibility.md) · [Audio pipeline: windows, inference, filtering](docs/audio-pipeline.md) · [Health monitoring](docs/health-monitoring.md)
- [SCRUM and responsibilities](docs/scrum.md) · [Roadmap](docs/roadmap.md) · [Indexed backlog](docs/backlog.md) · [Sprint 1 review](docs/sprint1-review.md)
- [MQTT and JSON](docs/mqtt.md) · [Mosquitto broker](docs/broker.md) · [Detection publishing](docs/detection-publishing.md) · [REST API](docs/api.md) · [Executable contracts](contracts/README.md) · [Daily aggregates](docs/daily-aggregates.md)
- [Privacy](docs/privacy.md) · [MVP validation](docs/acceptance.md) · [Sensor-to-dashboard demonstration](docs/pipeline-demo.md)
- [GitHub and Wiki configuration](docs/github-management.md)
- [How to contribute](CONTRIBUTING.md)

The original team includes David Fernández, Javier Santamaría, Elena Torralbo and Erik Eguskiza. **Elena confirmed the group of four on 06/11/2026.** This team confirmation is kept; no documentary approval is attributed to the lecturer. Javier is identified as `javiers2004`, with access and assignment of his ten issues verified on 06/11/2026.

## Raspberry Pi recovery

For the bounded sensor/LCD service, delayed startup and emergency disable
procedure, see [Raspberry Pi recovery](docs/raspberry-recovery.md).
