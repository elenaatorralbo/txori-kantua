# Audio pipeline: capture windows, inference and filtering

Issues [#15](https://github.com/elenaatorralbo/txori-kantua/issues/15)
(bounded capture windows),
[#16](https://github.com/elenaatorralbo/txori-kantua/issues/16) (inference)
and [#17](https://github.com/elenaatorralbo/txori-kantua/issues/17)
(filtering). Builds on the capture of #7, the BirdNET wrapper of #8 and the
privacy rules of [ADR 0006](adr/0006-transient-audio.md). The queue, inference
and filter classes were started by Elena in the integration branch
([pipeline-integration.md](pipeline-integration.md)); these issues complete
them without changing their interfaces.

> **Status: not run on the Raspberry Pi.** Everything below was tested with
> synthetic audio and fake capture processes, and on a laptop with a real
> USB interface. Results off the Pi are labelled as such and do not close
> any criterion that names the station.

## Bounded capture windows (#15)

```
 arecord ──pipe──▶ CaptureWorker ──put──▶ WindowQueue (2) ──pop──▶ consumer (inference)
 (raw PCM,          thread: fills a        drops the OLDEST          releases the window:
  no file)          pooled buffer          when full; expires        zeroed, back to the pool
                    with 3 s @ 48 kHz      windows older than 10 s
                          ▲                                                   │
                          └──────────────── WindowPool (4 buffers) ◀──────────┘
```

| Part | Module | Behaviour |
|---|---|---|
| Format | `audio.listener.model_config` | Always 48 kHz, mono, S16_LE, 3 s = 288 000 bytes: BirdNET's input. `hw:` if the card supports it natively, otherwise `plughw:` and ALSA converts |
| Buffers | `audio.pipeline.WindowPool` | Allocated once: queue capacity + 2 (one being captured, one being analysed). `acquire()` never allocates; if all are busy the window is skipped and counted |
| Queue | `audio.pipeline.WindowQueue` | Capacity 2. Full → the **oldest** window is dropped (`dropped`). A window that waited more than 10 s is discarded unanalysed (`expired`). `close()` wipes what is left |
| Wiping | `Window.release()` | Every exit path zeroes the buffer and returns it to the pool: analysed, failed, dropped, expired or shut down |
| Float copy | `audio.pipeline.Inference` | One reused float32 array; no new array per window |
| Device loss | `audio.listener.CaptureWorker` | Unplug, stall or open failure: the partial window is wiped, `arecord` stopped, and the device looked up again after 1, 2, 5, 10, then every 30 s. No temporary file at any point |
| Metrics | `stats` counters | Capture: `windows`, `sessions`, `reconnects`, `device_errors`, `stalls`, `open_failures`, `capture_errors`, `overruns`, `pool_exhausted`. Queue: `captured`, `dropped`, `expired`, `discarded_on_close`, `discarded_after_close`, `max_depth`. Inference: `processed`, `empty`, `detections`, `errors` |

Audio in RAM is fixed by configuration: 4 × 288 000 bytes of PCM plus one
576 000-byte float32 copy = 1.73 MB, inside ADR 0006's 2 MB. A slow consumer
changes only *which* windows are analysed, never how much memory is used.

Every window ends in exactly one counter, so the counters can be checked
against each other:

```
capture.windows = queue.captured + queue.discarded_after_close
queue.captured  = processed + errors + dropped + expired + discarded_on_close
```

`Window` never shows its samples in `repr`, so a traceback or a log line
cannot print audio.

### The 30-minute run

`python -m txori_kantua.audio.soak` runs capture and a consumer for a fixed
time and writes a Markdown report with the evidence header. It checks the
three criteria of #15 at once:

| Criterion of #15 | How the report checks it |
|---|---|
| A 30-minute run creates no audio on disk | Same file scan as `mic_check` (#11): everything created or modified during the run, audio-like files fail |
| A slow consumer does not grow RAM or the queue | Deepest queue ≤ capacity, every pool buffer free at the end, resident memory (VmRSS, sampled every 10 s) grows ≤ 5 MB after the first minute |
| Metrics count processed, dropped and errors | The accounting identity above holds |

On the Pi, in the slot for #15 (about 70 minutes):

```bash
. /opt/txori-kantua/venv/bin/activate      # or the checkout's .venv
S="python -m txori_kantua.audio.soak"
$S --minutes 30 > docs/evidence/$(date -u +%F)-issue-15-soak.md
$S --minutes 30 --consumer-delay 4.5 > docs/evidence/$(date -u +%F)-issue-15-slow-consumer.md
```

Run it as your own user (in the `audio` group). Use `sudo -E` only if the
report says some directories were unreadable. The default scan includes the
home directory, which is small on the Pi; on a laptop pass `--scan` with the
temporary directories and the checkout instead. Unplugging the USB interface
for a few seconds during the run is a useful extra check: the report must
show a `device_errors` count, a reconnection and still no audio file.

The inference run of #16 uses the same harness with the real model (see
below).

### Off-Pi verification (#15)

30/11/2026, laptop with Debian 12 x86_64, Python 3.11.2, Focusrite Scarlett
2i2 through `plughw` (nothing connected to its inputs). **This checks the
software, not the station.**

- `pytest tests/audio/test_bounded_windows.py`: pool reuse and exhaustion,
  double release, drop-oldest, expiry at exactly 10 s, close and late puts,
  wrong-size windows, no new memory under 500 overloaded puts (`tracemalloc`),
  reused float buffer, worker reconnection after unplug, stall and open
  failure with back-off, device re-scan, overruns across reconnections, the
  real subprocess path, and the soak report (including a planted WAV that
  must fail it).
- 30-minute run with a slow consumer, 30/11/2026, commit 387f28f
  (`python -m txori_kantua.audio.soak --minutes 30 --consumer-delay 4.5 --scan
  /tmp /var/tmp /dev/shm <checkout>`): **all three criteria PASS.**

  | Measure | Result |
  |---|---|
  | Windows captured | 600 in 30.1 min (one every 3.0 s), 1 capture session, 0 overruns |
  | Analysed / dropped / expired / wiped at shutdown | 400 / 198 / 0 / 2: balanced |
  | Deepest queue | 2 (capacity 2) |
  | Pool | 4 buffers, 1.2 MB, all free at the end |
  | Resident memory | 41.3 MB first, 43.0 MB max, 42.1 MB last; growth after the first minute 0.0 MB (180 samples) |
  | Audio-like files created | none (18 files changed in the scanned directories, all editor and tool files unrelated to the run) |

  The dropped windows are the expected degradation: a consumer taking 4.5 s
  per 3 s window analyses two windows in three, and memory does not move.
- The 30-minute run with the real model as consumer is in the #16 section.

## BirdNET inference and normalized detections (#16)

The model is loaded **once** per process (`BirdNet.from_dir`, which finds the
audio model and English labels of one precision in the layout of
`fetch_birdnet.sh`) and its SHA-256 is computed once for the version string.
Each window then goes through `Inference.process`:

| Step | What happens |
|---|---|
| Input | 16-bit PCM → float32 in [-1, 1) into one reused array; the window must be exactly 144 000 samples |
| Model | BirdNET V2.4, flat sigmoid of the logits (sensitivity 1.0); the time is measured per window |
| Candidates | At most 10 classes scoring ≥ 0.1 (`CANDIDATE_FLOOR`, BirdNET-Analyzer's default). Non-species classes (`Human vocal`, `Dog`, `Engine`…) are never candidates |
| Normalization | Confidence as a plain float in [0, 1] with 4 decimals; the filter sees the same rounded value that is published |
| Event | One v1 detection per accepted species (multi-label): `observed_at` = window start, `window_end` = start + 3 s, `model` = `BirdNET` + `GLOBAL_6K_V2.4-<precision>+sha256.<12 hex>`, `event_id` = `stable_event_id(station, observed_at, name, model_version)`. Validated against the contract when built |

A window ends in exactly one counter. `processed` means the model ran; of
those, `empty` means no event came out (no candidate, or all rejected by the
filter). `errors` means it failed, split into `input_errors` (malformed window
or timestamp) and `model_errors` (the model raised or returned non-finite
scores). **A model failure is never reported as "no bird".** The inference
service counts a failure and continues with the next window; after five
failures in a row it exits with code 1 so systemd restarts it.

Latency: the last 1 000 windows are kept (`Inference.latency()`: p50, p95,
max) and every window over ADR 0001's 1.0 s budget is counted
(`over_budget`). If the Pi does not meet the budget, the degradation is the
one #15 already validates: the queue drops the oldest window and the drop is
counted, so coverage falls but memory and delay stay bounded (ADR 0001,
"Plan to keep the capture pace").

### The inference service

`python -m txori_kantua.audio.service` (console script `txori-inference`)
connects everything: the capture thread of #15, `Inference`, the filter and
Javier's `DetectionPublisher` (#18), through Elena's `PublishingPipeline`.

```bash
# No broker, events as JSON lines on stdout, five minutes:
TXORI_BIRDNET_MODEL_DIR=/opt/txori-kantua/models/birdnet-v2.4 \
  python -m txori_kantua.audio.service --dry-run --minutes 5
# Production: deploy/systemd/txori-inference.service (installed by #29)
```

| Setting | Flag / environment | Default |
|---|---|---|
| Models | `--model-dir` / `TXORI_BIRDNET_MODEL_DIR` | `/opt/txori-kantua/models/birdnet-v2.4` |
| Precision, threads | `--precision`, `--threads` / `TXORI_BIRDNET_PRECISION`, `TXORI_BIRDNET_THREADS` | `fp32`, 1 (the Pi benchmark of #8 decides) |
| Device | `--device` / `TXORI_AUDIO_DEVICE` | First USB capture card, looked up again on every reconnection |
| Station, MQTT | `TXORI_STATION_ID`, `TXORI_MQTT_*` ([broker.md](broker.md)) | MQTT user `inference` |

Every 60 s, and once at exit, one JSON log line `audio metrics` carries the
counters of capture, queue, pool, inference, latency, filter and publisher.
They are numbers only. The health event contract has no field for them yet; if
the dashboard (#21) needs them, the contract is extended first.

`deploy/systemd/txori-inference.service` applies ADR 0006 to the process:
no writable path (`ProtectSystem=strict`, private `/tmp`, no state or log
directory), `LimitCORE=0`, `MemorySwapMax=0`, localhost-only network
(`IPAddressDeny=any`), only ALSA devices, `Type=notify` with a 60 s watchdog,
and `MemoryMax=640M` (ADR 0001: peak RSS ≤ 512 MB). It runs as `txori`, which
must be in the `audio` group. The test `test_inference_unit_keeps_audio_off_disk_and_network`
keeps these settings from being removed by accident.

### Evidence for #16

| Criterion of #16 | How it is checked |
|---|---|
| Authorised corpus produces reproducible normalized events | `python -m txori_kantua.audio.detect` runs the 71 windows of the #8 corpus twice through the station's path (PCM → `Inference` → filter → v1 event) with fixed synthetic times, and compares the SHA-256 of the events |
| Confidence in [0, 1] and model version recorded | Every event is validated by the contract; the report also checks the [0, 1] range, the 4 decimals and that `model.version` is the loaded model's |
| p95 latency meets the budget or a validated degradation exists | The same report (corpus) and the soak run with `--model-dir` (live microphone, 30 min) give p50/p95/max against 1.0 s |

Off-Pi results, 30/11/2026, laptop (Ryzen 7 5800X, Debian 12, Python 3.11.2,
`ai-edge-litert` 2.4.1, FP32, 1 thread). **These check the software, not
the Pi.**

| Run | Result |
|---|---|
| Corpus, 2 runs × 71 windows (`detect --runs 2`) | Identical SHA-256; 43 events with the threshold-only filter, each valid with version `GLOBAL_6K_V2.4-fp32+sha256.55f3e4055b1a`; 0 input or model errors; p50 26 ms, p95 27 ms, max 31 ms |
| Live, 30 min, Scarlett 2i2 with nothing connected (`soak --minutes 30 --model-dir …`, commit 6ee532e, Bizkaia filter) | 600 windows captured, 599 analysed, 1 wiped at shutdown, 0 dropped; 0 model errors; p50 52 ms, p95 56 ms, max 65 ms; RSS 161 → 188 MB in the first minute, then 0.0 MB growth; no audio file created; 0 detections (silence in, nothing out) |

Per-recording detections are in the corpus report: four of the five species
are found, and the blackbird recording is not (see #8). Without the filter
of #17 the lorikeet of #8 appears again.

On the Pi (after `fetch_birdnet.sh` and the benchmark of #8):

```bash
D=/opt/txori-kantua/models/birdnet-v2.4
python -m txori_kantua.audio.benchmark fetch      # corpus, once
python -m txori_kantua.audio.detect --model-dir $D --precision <chosen> \
  > docs/evidence/$(date -u +%F)-issue-16-corpus.md
python -m txori_kantua.audio.soak --minutes 30 --model-dir $D --precision <chosen> \
  > docs/evidence/$(date -u +%F)-issue-16-live.md
```

The second run is also the 30-minute "no audio on disk" run of #15 with
the real consumer.
