# Testing and continuous integration

Issue [#27](https://github.com/elenaatorralbo/txori-kantua/issues/27). Every
pull request runs the regression suite on GitHub Actions
([`.github/workflows/tests.yml`](../.github/workflows/tests.yml)) without
hardware and without production secrets. Physical tests are kept separate:
they are marked, never run in CI, and have the manual procedure below.
**A green CI run is software evidence only; it never replaces a test on the
Raspberry Pi** ([evidence/README.md](evidence/README.md)).

## What CI runs

| Job | What it proves | Needs |
|---|---|---|
| `unit` (Python 3.11 and 3.13) | Normal cases and critical failures of every interface with test doubles: contracts, builders, topics, publisher retries, ingest, storage idempotency and retention, API, LCD states, sensors, health, audio pipeline and filter. Also checks that the hardware tests still collect | Nothing: `pytest -m 'not hardware and not broker and not model'` |
| `integration` | A real Mosquitto with the repository's ACL and generated passwords, SQLite and the read API: delivery, duplicates, ACL denials, Last Will and a 60 s broker outage (`tools/verify_pipeline.py`, which runs the `broker` tests) | `apt` Mosquitto, a random loopback port, temporary files |
| `mutations` | Each interface, broken on purpose, makes its guarding tests fail (`tools/contract_mutations.py`; the table goes to the job summary) | Nothing |
| `model` | The real BirdNET V2.4 files: wrapper, corpus events reproducible, location/season model, packaged filter equal to the regenerated one | FP32 model and the authorised corpus, both checksum-pinned and cached between runs |

No job reads a secret, opens a device or contacts the station. JUnit reports of
the `unit` job are kept as artifacts of the run.

## Markers

| Marker | Meaning | Where it runs |
|---|---|---|
| *(none)* | Logic with doubles, temporary files and in-process fakes | Every PR, `unit` |
| `broker` | Needs a reachable Mosquitto | Every PR, `integration` |
| `model` | Needs the BirdNET files (`TXORI_BIRDNET_MODEL_DIR`) | Every PR, `model` |
| `hardware` | Needs the station: microphone, I2C, GPIO, installed models, system settings | **Only by hand on the Pi** ([procedure](#hardware-tests-on-the-pi)) |

`tests/conftest.py` skips a `hardware` test anywhere except a Raspberry Pi and
says why, so a skip can never be mistaken for a pass.
`tests/test_test_policy.py` fails if a test in `tests/hardware/` is not
marked, if another test imports a hardware library, or if the workflow starts
using secrets or running hardware tests.

## Normal cases and critical failures per interface

The interfaces are those of [interfaces.md](interfaces.md).
`tests/test_test_policy.py` checks that every test named here exists.

| Interface | Normal case | Critical failures | Broken on purpose |
|---|---|---|---|
| MQTT detections | `tests/contracts/test_mqtt_contracts.py::test_valid_example_is_accepted`, `tests/messaging/test_detection_publisher.py::test_an_event_reaches_two_independent_consumers` | `tests/contracts/test_mqtt_contracts.py::test_invalid_example_is_rejected` (audio, coordinates, confidence > 1, missing id…), `tests/messaging/test_detection_publisher.py::test_broker_down_delivers_on_return_without_changing_the_event` | `detection-confidence-range`, `detection-open-fields`, `detection-model-optional` |
| MQTT environment | `tests/environment/test_publisher.py::test_simulated_30_minutes_deliver_four_channels_and_unique_events` | `tests/environment/test_publisher.py::test_bad_sensor_does_not_block_three_good_channels`, `tests/contracts/test_mqtt_contracts.py::test_builder_rejects_a_filler_zero` | `environment-unit` |
| MQTT health | `tests/health/test_health_monitor.py::test_mqtt_publishes_the_same_event_retained_and_ingest_stores_it` | `tests/health/test_health_monitor.py::test_broker_outage_keeps_a_bounded_queue_and_the_monitor_running` | `health-cpu-range` |
| MQTT availability | `tests/messaging/test_client.py::test_on_connect_publishes_retained_online` | `tests/messaging/test_client.py::test_last_will_is_retained_offline_and_complies_with_the_contract`, `tests/broker/test_broker_live.py::test_last_will_publishes_offline_if_the_service_dies` | `availability-status` |
| Topics, ACL and size limit | `tests/contracts/test_mqtt_contracts.py::test_parse_topic_round_trip`, `tests/messaging/test_acl_file.py::test_each_producer_writes_its_topic` | `tests/broker/test_broker_live.py::test_write_outside_acl_reaches_no_consumer`, `tests/contracts/test_mqtt_contracts.py::test_decode_rejects_huge_payload_before_parsing_it` | `topic-root`, `payload-limit`, `timestamp-offsets` |
| `messaging.publisher` (retries, stable `event_id`) | `tests/messaging/test_detection_publisher.py::test_retry_keeps_identifier_observed_at_and_bytes` | `tests/messaging/test_detection_publisher.py::test_full_queue_stays_pending_and_flush_delivers_without_duplicates`, `tests/messaging/test_client.py::test_full_queue_is_reported_not_hidden` | `event-id-random` |
| Ingest → SQLite (idempotency, retention) | `tests/storage/test_storage.py::test_duplicate_restart_backup_restore` | `tests/storage/test_ingest_resilience.py::test_after_the_outage_redelivered_messages_are_stored_once`, `tests/storage/test_storage.py::test_invalid_and_collision_leave_original_intact`, `tests/storage/test_ingest.py::test_overflow_does_not_ack_unstored_messages` | `storage-duplicates` |
| REST API | `tests/api/test_api.py::test_empty_pages_and_pagination`, `tests/contracts/test_openapi_contract.py::test_agreed_endpoints_and_read_only` | `tests/api/test_api.py::test_missing_storage_is_503_not_empty`, `tests/api/test_api_hardening.py::test_unknown_parameters_are_rejected_not_ignored` | `openapi-path`, `api-page-limit` |
| Inference output and filter | `tests/audio/test_inference.py::test_events_are_normalized_valid_and_carry_the_model_version`, `tests/audio/test_filtering.py::test_inference_publishes_only_species_in_season_here` | `tests/audio/test_inference.py::test_model_failure_is_not_reported_as_no_detection`, `tests/audio/test_filtering.py::test_incomplete_configuration_is_rejected` | `filter-threshold-edge`, `human-classes` |
| Audio windows (privacy) | `tests/audio/test_bounded_windows.py::test_worker_stamps_window_start_in_utc_and_queues_it` | `tests/audio/test_bounded_windows.py::test_overload_drops_oldest_and_returns_buffers_to_the_pool`, `tests/audio/test_bounded_windows.py::test_soak_report_fails_when_audio_appears` | — |
| LCD station (states, languages, timeout) | `tests/test_display.py::test_touch_debounce_languages_and_long_names` | `tests/test_display.py::test_recent_stale_disconnected_and_duplicate`, `tests/test_lcd_station.py::test_mqtt_to_screen_reconnect_expiry_and_station_isolation` | `lcd-timeout` |
| ES/EU/EN name catalogue | `tests/test_lcd_station.py::test_bundled_catalogue_covers_evaluation_species` | `tests/test_lcd_station.py::test_invalid_catalogue` | — |
| Sensor adapters | `tests/environment/test_sensors.py` | `tests/environment/test_publisher.py::test_adapter_faults_leave_other_channels_publishable` | — |
| systemd units | `tests/deploy/test_systemd_units.py::test_new_units_run_a_console_script_from_the_venv` | `tests/deploy/test_systemd_units.py::test_no_service_runs_as_root`, `tests/deploy/test_systemd_units.py::test_secrets_only_through_environment_files` | — |

## A contract broken on purpose

`python tools/contract_mutations.py` copies the tracked files to a temporary
directory, applies one break, runs that interface's tests and expects them to
fail, then restores the file. The repository is never touched. A break that
no test notices ("survived") makes the job fail, and the fix is a new test,
not removing the break.

| Break | What changes |
|---|---|
| `detection-confidence-range` | Detection confidence may exceed 1 |
| `detection-open-fields` | Detections accept extra fields (the audio guard) |
| `detection-model-optional` | Model version no longer required |
| `environment-unit` | Temperature unit renamed |
| `health-cpu-range` | CPU above 100 % accepted |
| `availability-status` | `offline` removed from availability |
| `timestamp-offsets` | Timestamps with a UTC offset accepted |
| `topic-root` | Topic tree renamed |
| `payload-limit` | Payload limit no longer equal to the broker's |
| `event-id-random` | `stable_event_id` becomes random |
| `storage-duplicates` | A redelivered event is stored twice |
| `openapi-path` | `/detections` endpoint renamed |
| `api-page-limit` | Pages above 500 rows allowed |
| `lcd-timeout` | Screen stays on 30 s instead of 20 s |
| `filter-threshold-edge` | A score exactly at the threshold rejected |
| `human-classes` | `Human vocal` could become a candidate |

## Reproduce CI locally

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev,birdnet]'
.venv/bin/python -m pytest -m 'not hardware and not broker and not model'   # unit
.venv/bin/python tools/verify_pipeline.py --mosquitto /usr/sbin/mosquitto \
  --passwd /usr/bin/mosquitto_passwd                                          # integration
.venv/bin/python tools/contract_mutations.py                                  # mutations
bash deploy/provision/fetch_birdnet.sh --dest .models --only fp32
python -m txori_kantua.audio.benchmark fetch
TXORI_BIRDNET_MODEL_DIR=.models .venv/bin/python -m pytest -m 'model and not hardware'  # model
```

## Hardware tests on the Pi

`tests/hardware/` holds the checks that need the station. They read devices
and stop. The microphone test keeps one window in RAM and reports only its
level; the I2C test reads the BME280 chip id and nothing else; no service is
started or stopped.

| Test | Checks | If it fails |
|---|---|---|
| `test_running_on_a_raspberry_pi_5` | `/proc/device-tree/model` | Wrong machine |
| `test_usb_microphone_delivers_a_window_in_ram` | One 3 s window at 48 kHz mono through the station's own capture path; not silent-zero, not clipping | [audio-capture.md](audio-capture.md) |
| `test_i2c_bus_has_bme280_base_hat_adc_and_lcd` | BME280 (0x76/0x77, chip id 0x60), Base Hat ADC (0x08/0x04), LCD controller (0x3e) | [environment-sensors.md](environment-sensors.md), [lcd.md](lcd.md) |
| `test_gpio_character_device_is_available` | `/dev/gpiochip*` readable and writable by the user | [pir.md](pir.md) |
| `test_installed_birdnet_model_loads_and_scores_silence` | Installed model of the configured precision loads; silence scores < 0.5 | [birdnet-feasibility.md](birdnet-feasibility.md) |
| `test_privacy_configuration_keeps_audio_off_disk` | Swap only in RAM, no core dump storage | [privacy.md](privacy.md) |

Procedure (about 2 minutes; stop the inference service first because it owns
the microphone):

```bash
sudo systemctl stop txori-inference.service        # if installed
cd /opt/txori-kantua/app                            # or the checkout
/opt/txori-kantua/venv/bin/python -m pytest -m hardware -rA tests/hardware \
  | tee /tmp/hardware-tests.txt
sudo systemctl start txori-inference.service       # restore what was running
```

Copy the summary into a report in `docs/evidence/` with the standard header
(`YYYY-MM-DD-issue-27-hardware-tests.md`). The longer physical procedures
(10 windows and unplugging the microphone, 30-minute runs, PIR/touch cycles,
LCD photos, reboots) stay in the documents of their issues; these tests are
the quick check that the station is wired and configured before them.
