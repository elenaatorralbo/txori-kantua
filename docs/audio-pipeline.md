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
