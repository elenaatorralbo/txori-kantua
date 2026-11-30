"""Long capture run that produces the evidence of issue #15.

Captures 3 s windows into the bounded pool and queue for ``--minutes``
(30 by default) while a consumer empties the queue, then writes a Markdown
report with the header of ``docs/evidence/README.md``::

    python -m txori_kantua.audio.soak --minutes 30 > report.md
    python -m txori_kantua.audio.soak --minutes 10 --consumer-delay 4.5 > slow.md

The default consumer only computes the window level (RMS); ``--consumer-delay``
makes it slower than capture on purpose, to show that a slow consumer drops
windows instead of growing memory or the queue. ``--model-dir`` analyses
every window with BirdNET instead (#16) and adds latency and detection counts;
the events are counted, never published. The report checks:

1. no audio-like file was created during the run (same scan as ``mic_check``);
2. the queue never held more than its capacity and the resident memory did
   not grow after the warm-up minute beyond ``--rss-tolerance-mb``;
3. every captured window is accounted for: analysed, failed, dropped,
   expired or wiped at shutdown.

Nothing here writes audio; the report contains counters and levels only.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .birdnet import PRECISIONS
from .capture import ArecordStream, CaptureConfig
from .listener import CaptureWorker, auto_device
from .mic_check import MTIME_MARGIN_S, header, privacy_section
from .pipeline import MAX_WINDOW_AGE_S, Window, WindowPool, WindowQueue
from ..privacy import log_guard
from ..privacy.audit import DEFAULT_PATHS

log = logging.getLogger("txori_kantua.audio.soak")

StreamFactory = Callable[[CaptureConfig], ArecordStream]


def rss_bytes(status: Path = Path("/proc/self/status")) -> int | None:
    """Resident memory of this process (``VmRSS``), or ``None`` off Linux."""
    try:
        for line in status.read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class LevelConsumer:
    """Computes the RMS level of each window, optionally slower than real time."""

    def __init__(self, delay_s: float = 0.0, sleep: Callable[[float], None] = time.sleep) -> None:
        self.delay_s, self._sleep = delay_s, sleep
        self.stats: Counter[str] = Counter()
        self.levels_dbfs: list[float] = []

    def process(self, window: Window) -> None:
        try:
            values = np.frombuffer(window.pcm, dtype="<i2").astype(np.float32)
            rms = float(np.sqrt(np.mean(values * values))) / 32768.0
            del values
            if len(self.levels_dbfs) < 10_000:  # bounded: about 80 KB
                self.levels_dbfs.append(20 * math.log10(rms) if rms > 0 else -math.inf)
            if self.delay_s:
                self._sleep(self.delay_s)
            self.stats["processed"] += 1
        except Exception:
            self.stats["errors"] += 1
            raise
        finally:
            window.release()


class InferenceConsumer:
    """Runs the real model on each window (#16); events are counted, not sent."""

    def __init__(self, inference) -> None:
        self.inference = inference
        self.species: Counter[str] = Counter()

    @property
    def stats(self) -> Counter[str]:
        return self.inference.stats

    def process(self, window: Window) -> None:
        events = self.inference.process(window)  # releases the window, counts errors
        self.species.update(e["species"]["scientific_name"] for e in events)


def consume(queue: WindowQueue, consumer, stop: threading.Event, *, poll_s: float = 0.05) -> None:
    """Empty the queue until ``stop``. A consumer error is counted, not fatal."""
    while not stop.is_set():
        window = queue.pop()
        if window is None:
            stop.wait(poll_s)
            continue
        try:
            consumer.process(window)
        except Exception as exc:  # counted by the consumer; keep listening
            log.warning("window processing failed", extra={"error": f"{type(exc).__name__}: {exc}"})
        finally:
            window.release()  # idempotent; consumers normally release already


@dataclass
class SoakResult:
    seconds: float
    capture: dict[str, int]
    queue: dict[str, int]
    consumer: dict[str, int]
    pool_size: int
    pool_bytes: int
    pool_available_at_end: int
    queue_capacity: int
    queue_max_depth: int
    rss_samples: list[tuple[float, int]] = field(default_factory=list)
    device: str | None = None
    last_error: str | None = None

    @property
    def accounted(self) -> int:
        q = self.queue
        return (self.consumer.get("processed", 0) + self.consumer.get("errors", 0)
                + q.get("dropped", 0) + q.get("expired", 0) + q.get("discarded_on_close", 0))

    @property
    def balanced(self) -> bool:
        """Every window the capture produced ends in exactly one counter."""
        q = self.queue
        return (self.capture.get("windows", 0) == q.get("captured", 0) + q.get("discarded_after_close", 0)
                and q.get("captured", 0) == self.accounted)

    def rss_growth(self, warmup_s: float) -> int | None:
        after = [rss for t, rss in self.rss_samples if t >= warmup_s]
        if len(after) < 2:
            return None
        return max(after) - after[0]


def run_soak(
    device: str | Callable[[], str],
    seconds: float,
    *,
    consumer=None,
    queue_capacity: int = 2,
    max_age_s: float = MAX_WINDOW_AGE_S,
    stall_timeout_s: float = 2.0,
    stream_factory: StreamFactory = ArecordStream,
    sample_every_s: float = 10.0,
    log_every_s: float = 60.0,
    clock: Callable[[], float] = time.monotonic,
    stop: threading.Event | None = None,
) -> SoakResult:
    """Capture for ``seconds`` with a bounded queue and return the counters."""
    consumer = consumer or LevelConsumer()
    queue = WindowQueue(queue_capacity, max_age_s=max_age_s)
    pool = WindowPool.for_queue(queue)
    worker = CaptureWorker(device, pool, queue, stall_timeout_s=stall_timeout_s,
                           stream_factory=stream_factory)
    stop = stop or threading.Event()
    capture_thread = threading.Thread(target=worker.run, args=(stop,), name="capture", daemon=True)
    consumer_thread = threading.Thread(target=consume, args=(queue, consumer, stop),
                                       name="consumer", daemon=True)
    samples: list[tuple[float, int]] = []
    started = clock()
    capture_thread.start()
    consumer_thread.start()
    next_sample = next_log = started
    try:
        while not stop.is_set():
            now = clock()
            elapsed = now - started
            if elapsed >= seconds:
                break
            if now >= next_sample:
                rss = rss_bytes()
                if rss is not None:
                    samples.append((elapsed, rss))
                next_sample += sample_every_s
            if now >= next_log:
                log.info("audio metrics %s", json.dumps({
                    "elapsed_s": round(elapsed), "queue_depth": len(queue),
                    "capture": worker.metrics(), "queue": dict(queue.stats),
                    "consumer": dict(consumer.stats)}, sort_keys=True))
                next_log += log_every_s
            stop.wait(min(0.5, sample_every_s, max(0.0, seconds - elapsed)))
    finally:
        stop.set()
        capture_thread.join(timeout=stall_timeout_s + 10)
        consumer_thread.join(timeout=30)
        queue.close()
    return SoakResult(
        seconds=clock() - started, capture=worker.metrics(), queue=dict(queue.stats),
        consumer=dict(consumer.stats), pool_size=pool.size, pool_bytes=pool.bytes,
        pool_available_at_end=pool.available, queue_capacity=queue.capacity,
        queue_max_depth=queue.max_depth, rss_samples=samples, device=worker.device,
        last_error=worker.last_error)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _mb(value: int | None) -> str:
    return "n/a" if value is None else f"{value / 1e6:.1f} MB"


def result_section(result: SoakResult, *, warmup_s: float, rss_tolerance_mb: float,
                   consumer_delay_s: float) -> tuple[str, bool, bool]:
    growth = result.rss_growth(warmup_s)
    bounded = (result.queue_max_depth <= result.queue_capacity
               and result.pool_available_at_end == result.pool_size
               and growth is not None and growth <= rss_tolerance_mb * 1e6)
    q, c, k = result.queue, result.capture, result.consumer
    rss = [r for _, r in result.rss_samples]
    lines = [
        f"Ran {result.seconds / 60:.1f} min on `{result.device}`. "
        f"Consumer delay per window: {consumer_delay_s:.1f} s "
        f"({'slower' if consumer_delay_s > 3 else 'faster'} than the 3 s capture pace).",
        "",
        "| Counter | Value |",
        "|---|---|",
        f"| Windows captured | {c.get('windows', 0)} |",
        f"| Windows analysed by the consumer | {k.get('processed', 0)} |",
        f"| Consumer errors | {k.get('errors', 0)} |",
        f"| Dropped (queue full, oldest first) | {q.get('dropped', 0)} |",
        f"| Expired (older than the maximum age) | {q.get('expired', 0)} |",
        f"| Wiped at shutdown | {q.get('discarded_on_close', 0) + q.get('discarded_after_close', 0)} |",
        f"| Capture sessions / reconnections | {c.get('sessions', 0)} / {c.get('reconnects', 0)} |",
        f"| Device errors / stalls / open failures | {c.get('device_errors', 0)} / "
        f"{c.get('stalls', 0)} / {c.get('open_failures', 0)} |",
        f"| arecord overruns | {c.get('overruns', 0)} |",
        f"| Pool exhausted | {c.get('pool_exhausted', 0)} |",
        "",
        f"- Queue: capacity {result.queue_capacity}, deepest {result.queue_max_depth}.",
        f"- Audio pool: {result.pool_size} buffers, {_mb(result.pool_bytes)} allocated once; "
        f"{result.pool_available_at_end} of {result.pool_size} free at the end.",
        f"- Resident memory: first {_mb(rss[0] if rss else None)}, max {_mb(max(rss) if rss else None)}, "
        f"last {_mb(rss[-1] if rss else None)}; growth after the first {warmup_s:.0f} s: "
        f"{_mb(growth)} (tolerance {rss_tolerance_mb:.0f} MB), {len(rss)} samples.",
        f"- Accounting: {c.get('windows', 0)} captured = "
        f"{result.accounted + q.get('discarded_after_close', 0)} analysed + failed + "
        f"dropped + expired + wiped: **{'balanced' if result.balanced else 'NOT balanced'}**.",
    ]
    if result.last_error:
        lines.append(f"- Last capture error: `{result.last_error}`")
    return "\n".join(lines), bounded, result.balanced


def inference_section(consumer: InferenceConsumer) -> str:
    inference, stats = consumer.inference, consumer.stats
    latency = inference.latency()
    ms = lambda v: f"{v * 1000:.0f} ms"  # noqa: E731
    species = ", ".join(f"{name} ({n})" for name, n in consumer.species.most_common(10)) or "none"
    return "\n".join([
        f"- Model version `{inference.version}`; filter `{getattr(inference.filter, 'revision', '?')}`.",
        f"- Windows: {stats.get('processed', 0)} analysed, {stats.get('empty', 0)} without detections, "
        f"{stats.get('model_errors', 0)} model errors, {stats.get('input_errors', 0)} input errors.",
        f"- Latency (last {latency['windows']} windows): p50 {ms(latency['p50_s'])}, "
        f"p95 {ms(latency['p95_s'])}, max {ms(latency['max_s'])}; budget {ms(latency['budget_s'])}: "
        f"**{'within' if latency['within_budget'] else 'NOT within'}**.",
        f"- Detections (metadata only, not published): {stats.get('detections', 0)}; species: {species}.",
    ])


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m txori_kantua.audio.soak",
                                description=__doc__.split("\n\n")[0])
    p.add_argument("--device", help="ALSA device; default: first USB capture card")
    duration = p.add_mutually_exclusive_group()
    duration.add_argument("--minutes", type=float, default=30.0)
    duration.add_argument("--seconds", type=float, help="duration in seconds (overrides --minutes)")
    p.add_argument("--consumer-delay", type=float, default=0.0,
                   help="seconds the consumer spends per window (> 3 simulates a slow consumer)")
    p.add_argument("--queue", type=int, default=2, help="queue capacity in windows (ADR 0006: 2)")
    p.add_argument("--warmup", type=float, default=60.0, help="seconds ignored for memory growth")
    p.add_argument("--rss-tolerance-mb", type=float, default=5.0)
    p.add_argument("--stall-timeout", type=float, default=2.0)
    p.add_argument("--scan", nargs="*", default=list(DEFAULT_PATHS),
                   help="directories checked for audio files created during the run")
    model = p.add_argument_group("inference (#16): analyse the windows with BirdNET instead of levels")
    model.add_argument("--model-dir", help="fetch_birdnet.sh directory; enables the real model")
    model.add_argument("--precision", choices=PRECISIONS, default="fp32")
    model.add_argument("--threads", type=int, default=1)
    model.add_argument("--threshold", type=float, default=0.5)
    return p


def inference_consumer(args: argparse.Namespace) -> InferenceConsumer:
    from .birdnet import BirdNet
    from .filtering import ConfidenceFilter
    from .pipeline import Inference

    model = BirdNet.from_dir(args.model_dir, args.precision, num_threads=args.threads)
    return InferenceConsumer(Inference(model, ConfidenceFilter(args.threshold), "soak-run"))


def main(argv: Sequence[str] | None = None, *, stream_factory: StreamFactory = ArecordStream,
         device_resolver: Callable[[], str] = auto_device,
         consumer_factory: Callable[[argparse.Namespace], object] = inference_consumer) -> int:
    args = build_parser().parse_args(argv)
    seconds = args.seconds if args.seconds is not None else args.minutes * 60
    if not math.isfinite(seconds) or seconds <= 0 or args.consumer_delay < 0 or args.warmup < 0:
        print("duration must be positive; delays and warm-up not negative", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    log_guard.install()
    # Loading the model (once) happens before the run so it does not count.
    consumer = consumer_factory(args) if args.model_dir else LevelConsumer(args.consumer_delay)
    since = time.time() - MTIME_MARGIN_S
    result = run_soak(args.device or device_resolver, seconds,
                      consumer=consumer, queue_capacity=args.queue,
                      stall_timeout_s=args.stall_timeout, stream_factory=stream_factory,
                      sample_every_s=min(10.0, max(0.1, seconds / 20)))
    warmup = min(args.warmup, seconds / 2)
    body, bounded, balanced = result_section(result, warmup_s=warmup,
                                             rss_tolerance_mb=args.rss_tolerance_mb,
                                             consumer_delay_s=args.consumer_delay)
    privacy, no_audio = privacy_section(since, args.scan)
    captured = result.capture.get("windows", 0) > 0
    verdict = lambda ok: "PASS" if ok else "FAIL"  # noqa: E731
    print("\n".join([
        "# Issue #15 — bounded in-memory capture run",
        "",
        header("#15", module="txori_kantua.audio.soak"),
        f"- **Expected result:** no audio file created; queue ≤ {args.queue} windows; memory flat "
        "after warm-up; every window counted once",
        f"- **Observed result:** see the criteria below ({verdict(captured and no_audio and bounded and balanced)})",
        "- **Limitations and pending tests:** _fill in_ (a run off the Pi is not Pi evidence)",
        "",
        "## Criteria",
        "",
        "| Criterion of #15 | Result |",
        "|---|---|",
        f"| Run creates no audio on disk | {verdict(no_audio and captured)} |",
        f"| Slow consumer does not grow RAM or queue | {verdict(bounded)}"
        + ("" if args.consumer_delay > 3 else " (consumer not slower than capture: rerun with "
           "`--consumer-delay 4.5` to exercise it)") + " |",
        f"| Metrics account for processed, dropped and errors | {verdict(balanced)} |",
        "",
        "## Capture and queue",
        "",
        body,
        "",
        *(["## Inference", "", inference_section(consumer), ""] if isinstance(consumer, InferenceConsumer) else []),
        "## Files created during the run",
        "",
        privacy,
    ]))
    return 0 if captured and no_audio and bounded and balanced else 1


if __name__ == "__main__":
    sys.exit(main())
