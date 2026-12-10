# 0005 — Deploy every station process as a systemd unit

- **Status:** Proposed
- **Proposed on:** 05/12/2026
- **Owner:** Javier Santamaría — [javiers2004](https://github.com/javiers2004)
- **Issue:** [#29](https://github.com/elenaatorralbo/txori-kantua/issues/29)
- **Accepted on:** —

## Context

The MVP must start and recover without interactive login after two full
reboots of the Pi. By December the repository already had units for the
legacy sensor/LCD station, the health monitor and inference, each written for
its own issue, but none for ingest, the API or the sensor publisher, and two
installation layouts that do not fit together (see
[operations](../operations.md)).

## Decision

**Every in-house process runs as a systemd unit** from the virtual environment
in `/opt/txori-kantua/venv`, with the code in `/opt/txori-kantua/app` and the
console scripts of `pyproject.toml` as entry points. Mosquitto and Grafana run
from their Raspberry Pi OS packages. **No containers on the Pi**:
`deploy/grafana/docker-compose.yml` stays a laptop preview with synthetic data.

Rules common to every unit, checked by `tests/deploy/test_systemd_units.py`:

- A non-root user (`txori`, or `txori-monitor` for the health monitor),
  `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`.
- `LimitCORE=0`: no core dump can take audio to disk (ADR 0006).
- `ConditionPathExists=!/boot/firmware/TXORI_DISABLED`: the kill switch of
  [recovery](../raspberry-recovery.md) stops every unit, not only the station.
- Secrets only through `EnvironmentFile=/etc/txori-kantua/mqtt/<service>.env`.
- Weak dependencies (`Wants=`, never `Requires=`): a process survives the
  broker going down and reconnects on its own.
- The sensor publisher and the legacy station read the same I2C bus, so the
  publisher declares `Conflicts=txori-kantua.service`.

`deploy/systemd/install_services.sh` installs ingest, API, daily backup and
health monitor; `--with-sensors` replaces the legacy station by the MQTT
publisher and `--with-inference` adds inference.

## Alternatives considered

| Alternative | For | Against | Why not now |
|---|---|---|---|
| Docker Compose for the whole stack | One file describes the deployment | USB, I2C and GPIO need mapped devices and groups; ARM64 images to validate; one more layer to debug at the demonstration | Validation cost without benefit for a single device |
| Keep the legacy station layout (`/opt/txori-kantua/src` and system Python) | Already validated on 12/11 | No virtual environment, so no pinned dependencies and no console scripts; cannot host ingest or the API | It is the inconsistency this ADR removes |
| `cron @reboot` or `rc.local` | Trivial | No restart on failure, no ordering, no limits or isolation | Does not meet "recovers without intervention" |

## Consequences

- One `systemctl` and one `journalctl -u 'txori-*'` operate the station.
- Until the LCD has a verified backlight adapter and a touch sensor (#22),
  choosing `--with-sensors` leaves the LCD off: the legacy station is the only
  thing driving it today. This is a team decision for the demonstration.
- Hardware services need supplementary groups and device allow-lists, and
  justify them in their unit.

## Review criteria

- A hardware service cannot work with an unprivileged user and its groups.
- Recovery after reboot fails because of start ordering and unit dependencies
  cannot fix it.
- A service exceeds its memory limit in sustained operation (ADR 0007).

## Evidence

Pending, produced by #29 on the Pi: `systemd-analyze verify` without errors and
two `deploy/systemd/check_recovery.sh` reports ending in RECOVERED after two
full reboots without intervention.
