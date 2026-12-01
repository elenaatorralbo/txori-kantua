# Sensor-to-dashboard demonstration (issue #23)

Procedure for the physical demonstration of the 3 December review: three
physical changes of condition, each visible on the dashboard and stored, with
every stage linked by `event_id` and UTC time.

> **Status: not run.** This is the procedure and the tooling. The trace tool
> is tested only with synthetic events (`pytest tests/test_trace_pipeline.py`).
> No criterion of #23 is met until the run below is done on the Raspberry Pi
> and its report is reviewed.

## What has to be running

| Stage | Process | How to check it |
|---|---|---|
| Broker | Mosquitto with the repository ACL ([broker.md](broker.md)) | `sudo deploy/mosquitto/check_broker.sh` exits 0 |
| Storage | `python -m txori_kantua.ingest` ([pipeline-integration.md](pipeline-integration.md)) | the database file exists and grows |
| Sensors | `python -m txori_kantua.environment.publisher`, stderr kept in a file | one `environment event_id=… confirmed=True` line every 30 s |
| Dashboard | Grafana with the provisioned dashboard (`dashboards/txori*.json`, issue #21; the *2 · Environment* tab) | the environmental panels show the last minutes |

The sensor/LCD station service uses the same I2C bus: stop it first, as in
[environment-sensors.md](environment-sensors.md), and start it again at the end.

## Run

All times in UTC (`date -u +%Y-%m-%dT%H:%M:%SZ`). Reserve the Pi: the run takes
about 15 minutes and it is repeated once.

1. Note the commit (`cat /opt/txori-kantua/app/COMMIT`) and the start time.
2. Start the publisher with a 10-second interval so each condition gets several
   readings, keeping its log. It connects as the MQTT user `sensors`: load its
   credential first, as a user allowed to read it, or the broker rejects the
   connection and nothing is stored:

   ```sh
   set -a; . /etc/txori-kantua/mqtt/sensors.env; set +a
   TXORI_STATION_ID=station-01 python -m txori_kantua.environment.publisher \
       --interval 10 --seconds 600 2> sensors.log
   ```

3. Apply three changes, **two minutes each**, and write down the time each one
   starts and ends. They are the conditions already validated in #4:

   | # | Change | Channel expected to move |
   |---|---|---|
   | 1 | Cover the light sensor completely | light drops |
   | 2 | Light it with a phone torch at about 10 cm | light rises |
   | 3 | Breathe gently on the BME280 for 20–30 s | humidity and temperature rise |

4. For each change, watch the dashboard (refresh 30 s, range "Last 15 minutes")
   and take a screenshot **when the new value appears**, with the Grafana time
   visible. No people, network names or addresses in the picture.
5. When the publisher ends, produce the trace of the whole window:

   ```sh
   python tools/trace_pipeline.py --db /var/lib/txori-kantua/events.sqlite \
       --from <start> --to <end> --journal sensors.log > trace.md
   ```

   Each row is one event: its `event_id`, when it was observed, whether the
   broker confirmed the publication, when it was stored and the values the
   dashboard view returns. The last line gives the slowest observation-to-storage
   time and the resulting bound for the dashboard.
6. **Failure and recovery.** Repeat steps 2–5 with a shorter run
   (`--seconds 300`) and, in the middle, restart the broker
   (`sudo systemctl restart mosquitto`). Record what the trace shows for the
   events around the restart (`unconfirmed`, late `received_at`, missing rows).
7. Start the station service again. Copy [the report template](templates/issue-23-pipeline-demo.md)
   to `docs/evidence/YYYY-MM-DD-issue-23-pipeline-demo.md`, paste both traces and
   link the screenshots. Open a PR with `Refs #23`; someone who did not run the
   test reviews it.

## Reading the result

| Criterion of #23 | What shows it |
|---|---|
| Three physical changes generate a visible and stored reading | For each change: trace rows inside its time interval whose value moved, and the screenshot of the panel |
| Evidence links each stage with identifier and date | One trace row per event: same `event_id` in the publisher log, in storage and in the dashboard view, with `observed_at` and `received_at` |
| Minutes of 03/12 include video or screenshots and real limitations; simulated data is separate | The report and its *Limitations* section. Synthetic verification stays in `docs/evidence/2026-11-17-pipeline/` and is not mixed with this run |

## Limitations

- The trace proves that the event is in the view Grafana queries, not that the
  panel was looked at: the screenshots are the evidence for "visible".
- `observed_at` and `received_at` both come from the station clock. A clock
  step during the run makes the difference meaningless; check that the clock
  is synchronised first (`timedatectl`).
- Light is `raw`, not lux. The trace and the dashboard show the unit of each
  value as stored.
- Bird detections are not part of this run: they depend on the microphone and
  model evidence of #15–#17 and #25.
