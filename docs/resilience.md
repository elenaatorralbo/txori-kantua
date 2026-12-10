# Reconnection, duplicates and degraded operation (issue #26)

What happens when a part of the station fails, and which test or procedure
backs each acceptance criterion of
[#26](https://github.com/elenaatorralbo/txori-kantua/issues/26).

> **Status.** Every behaviour below is covered by automated tests, and the
> 60-second broker outage runs in CI against a real, isolated Mosquitto.
> **Nothing has been run on the Raspberry Pi yet**: the physical procedure at
> the end is pending.

## Behaviour per failure

| Failure | Behaviour | What can be lost |
|---|---|---|
| Broker down | Producers keep up to 1,000 QoS 1 messages each and deliver them on reconnection (1–60 s backoff). Ingest keeps a persistent session, so the broker queues messages for it while it is away | Only beyond those caps |
| Duplicate delivery or resend | `event_id` is the primary key: the duplicate is counted, never stored twice | Nothing |
| Invalid message or unknown version | Counted as `invalid`, acknowledged, its content never logged; the consumer carries on | The invalid message |
| Storage down | Ingest does not acknowledge the message, retries with 1–60 s backoff and stops reading when its 1,000-message queue is full; the broker redelivers later | Only beyond the broker cap (`max_queued_messages`) |
| **Low disk** (less than `TXORI_MIN_FREE_BYTES`, 2 GiB by default) | Environment and health events are acknowledged **without being stored** and counted as `shed`; detections and availability are still stored. It ends by itself when space comes back | The environmental and health series while it lasts |
| Inference or broker connection lost, as seen by the LCD | The display shows "No recent data" after 5 minutes without a detection, and "MQTT disconnected" without a broker | — |

Low-disk mode exists so that a nearly full card keeps recording the valuable,
low-volume data instead of blocking every kind. The daily retention purge is
what frees space again ([ADR 0007](adr/0007-retention.md)).

## Acceptance criteria

| Criterion of #26 | Evidence | On the Pi |
|---|---|---|
| A 60 s MQTT outage and its recovery do not duplicate observations | `tools/verify_pipeline.py` (CI job `integration`): stops a real broker for `--outage-seconds 60`, publishes during the outage, restarts it and checks that the API still returns a single stored detection; `tests/storage/test_ingest_resilience.py::test_after_the_outage_redelivered_messages_are_stored_once` | Pending |
| A storage outage does not cause unbounded memory growth | `test_storage_outage_keeps_memory_bounded_and_nothing_is_acknowledged` (5,000 messages, queue of 100); `tests/storage/test_ingest.py::test_overflow_does_not_ack_unstored_messages` | Pending |
| Invalid messages are logged without blocking the consumer and the LCD shows absence of data | `tests/storage/test_ingest.py` (invalid, deep JSON and NaN payloads); `tests/test_display.py::test_recent_stale_disconnected_and_duplicate` for "No recent data" and "MQTT disconnected" | LCD pending #22 |

Low disk: `test_low_disk_keeps_detections_and_sheds_environment_and_health`
and the other tests in `tests/storage/test_ingest_resilience.py`.

## Physical procedure (pending)

On the Pi with the units of [operations](operations.md) installed and sensors
publishing. Record the result in [docs/evidence/](evidence/README.md).

1. **Broker outage:** `txori-storage stats`, then `sudo systemctl stop mosquitto`,
   wait 60 s, `sudo systemctl start mosquitto`. After two minutes the event
   count has grown without duplicates and `journalctl -u txori-ingest` shows the
   reconnection.
2. **Storage outage:** `sudo chmod a-w /var/lib/txori-kantua` for five minutes,
   watching `systemctl status txori-ingest` (memory must stay flat and the log
   show spaced retries), then restore `0750` and check that the queued events
   arrive once.
3. **Low disk:** restart ingest with `TXORI_MIN_FREE_BYTES` above the real free
   space (`systemctl edit txori-ingest`); environment events stop growing while
   detections keep arriving. Remove the override afterwards.
4. **LCD without data:** stop inference and the broker in turn and observe the
   two messages on the display (needs #22).
