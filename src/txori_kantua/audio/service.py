"""Inference service: microphone → bounded windows → BirdNET → filter → MQTT.

Issues #15–#17 put together, publishing through the detection publisher of
#18. One process, two threads:

* ``capture``: :class:`~txori_kantua.audio.listener.CaptureWorker` fills
  pooled 3 s windows and puts them in the bounded queue (ADR 0006);
* main: :class:`~txori_kantua.audio.pipeline.PublishingPipeline` takes the
  freshest window, runs the model (loaded **once**), filters the candidates
  and publishes the validated v1 events, retrying pending ones on idle ticks.

Usage::

    txori-inference                                  # systemd unit, MQTT user "inference"
    txori-inference --dry-run --minutes 5            # no broker: events as JSON lines on stdout

Every ``--metrics-interval`` seconds one JSON log line ``audio metrics``
carries the counters of capture, queue, inference, filter and publisher plus
the latency percentiles: numbers only, never samples. A model failure is
counted and the next window is analysed; ``--max-consecutive-errors`` failures
in a row stop the service with exit code 1 so systemd restarts it.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

from .birdnet import DEFAULT_MODEL_DIR, PRECISIONS, BirdNet
from .filtering import ConfidenceFilter
from .listener import CaptureWorker, auto_device
from .pipeline import Inference, PublishingPipeline, WindowPool, WindowQueue
from ..health import jsonlog
from ..privacy import log_guard
from ..station import notify

log = logging.getLogger("txori_kantua.audio.service")


class StdoutPublisher:
    """``--dry-run`` stand-in for the MQTT publisher: one JSON line per event."""

    def __init__(self, stream=None) -> None:
        self._stream = stream or sys.stdout
        self.stats: Counter[str] = Counter()
        self.pending = 0

    def flush(self) -> int:
        return 0

    def publish_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self._stream.write(json.dumps(event, sort_keys=True) + "\n")
        self._stream.flush()
        self.stats["published"] += 1
        return event


def snapshot(worker: CaptureWorker, queue: WindowQueue, pool: WindowPool, inference: Inference,
             publisher: Any, loop: Counter) -> dict[str, Any]:
    """Every counter of the pipeline in one JSON-serialisable dict."""
    latency = {k: (round(v, 4) if isinstance(v, float) and math.isfinite(v) else v)
               for k, v in inference.latency().items()}
    return {
        "capture": worker.metrics(),
        "queue": {**queue.stats, "depth": len(queue), "max_depth": queue.max_depth,
                  "capacity": queue.capacity},
        "pool": {"size": pool.size, "free": pool.available, **pool.stats},
        "inference": dict(inference.stats),
        "latency": {k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                    for k, v in latency.items()},
        "filter": {"revision": getattr(inference.filter, "revision", None), **inference.filter.stats},
        "publisher": {**publisher.stats, "pending": publisher.pending},
        "loop": dict(loop),
    }


def run_service(
    pipeline: PublishingPipeline,
    worker: CaptureWorker,
    pool: WindowPool,
    stop: threading.Event,
    *,
    seconds: float = 0.0,
    metrics_every_s: float = 60.0,
    max_consecutive_errors: int = 5,
    heartbeat: Callable[[], None] = lambda: None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Run until ``stop`` (or for ``seconds``). Returns the exit code."""
    queue, inference, publisher = pipeline.windows, pipeline.inference, pipeline.publisher
    loop: Counter[str] = Counter()
    capture = threading.Thread(target=worker.run, args=(stop,), name="capture", daemon=True)
    capture.start()
    started = next_metrics = clock()
    next_beat = started
    consecutive = 0
    code = 0
    try:
        while not stop.is_set():
            now = clock()
            if seconds and now - started >= seconds:
                break
            if not capture.is_alive():
                # An unexpected error ended the capture thread: without audio the
                # service must not look healthy, so exit and let systemd restart it.
                log.error("capture thread stopped; exiting for a restart")
                code = 1
                break
            if now >= next_metrics:
                log.info("audio metrics", extra={"metrics": snapshot(
                    worker, queue, pool, inference, publisher, loop)})
                next_metrics += metrics_every_s
            had_window = len(queue) > 0
            try:
                pipeline.step()
                if had_window:
                    consecutive = 0
            except Exception as exc:  # the window was already wiped and returned
                consecutive += 1
                loop["step_errors"] += 1
                log.warning("window failed", extra={"error": f"{type(exc).__name__}: {exc}",
                                                    "consecutive": consecutive})
                if consecutive >= max_consecutive_errors:
                    log.error("too many consecutive failures; exiting for a restart")
                    code = 1
                    break
            if now >= next_beat:  # only from a loop that is still making progress
                heartbeat()
                next_beat = now + 1.0
            if not had_window:
                stop.wait(0.05)
    finally:
        stop.set()
        capture.join(timeout=worker.stall_timeout_s + 10)
        queue.close()
        log.info("audio metrics", extra={"metrics": snapshot(worker, queue, pool, inference,
                                                             publisher, loop), "final": True})
    return code


def build_parser() -> argparse.ArgumentParser:
    env = os.environ.get
    p = argparse.ArgumentParser(prog="txori-inference", description=__doc__.split("\n\n")[0])
    p.add_argument("--model-dir", default=env("TXORI_BIRDNET_MODEL_DIR", str(DEFAULT_MODEL_DIR)))
    p.add_argument("--precision", choices=PRECISIONS, default=env("TXORI_BIRDNET_PRECISION", "fp32"),
                   help="decided by the Pi benchmark of #8 (ADR 0001)")
    p.add_argument("--threads", type=int, default=int(env("TXORI_BIRDNET_THREADS", "1")))
    p.add_argument("--device", default=env("TXORI_AUDIO_DEVICE"),
                   help="ALSA device; default: first USB capture card, looked up on every reconnection")
    p.add_argument("--threshold", type=float, default=float(env("TXORI_CONFIDENCE_THRESHOLD", "0.5")),
                   help="confidence threshold")
    p.add_argument("--queue", type=int, default=2, help="windows waiting for inference (ADR 0006: 2)")
    p.add_argument("--metrics-interval", type=float, default=60.0)
    p.add_argument("--max-consecutive-errors", type=int, default=5)
    p.add_argument("--minutes", type=float, default=0.0, help="stop after this time; 0 runs until stopped")
    p.add_argument("--dry-run", action="store_true", help="no MQTT: print events to stdout")
    return p


def make_filter(args: argparse.Namespace):
    return ConfidenceFilter(args.threshold)


def main(argv: Sequence[str] | None = None, *,
         model_loader: Callable[..., Any] = BirdNet.from_dir,
         worker_factory: Callable[..., CaptureWorker] = CaptureWorker,
         connection_factory: Callable[[], Any] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.minutes < 0 or args.threads < 1 or args.max_consecutive_errors < 1 or args.metrics_interval <= 0:
        print("invalid duration, threads, error limit or metrics interval", file=sys.stderr)
        return 2
    jsonlog.configure()
    log_guard.install()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    filter_ = make_filter(args)
    model = model_loader(args.model_dir, args.precision, num_threads=args.threads)
    station_id = os.environ.get("TXORI_STATION_ID", "station-01" if args.dry_run else "")
    if not station_id:
        print("missing station_id: set TXORI_STATION_ID", file=sys.stderr)
        return 2
    inference = Inference(model, filter_, station_id)
    queue = WindowQueue(args.queue)
    pool = WindowPool.for_queue(queue)
    worker = worker_factory(args.device or auto_device, pool, queue)
    log.info("inference starting", extra={
        "model_version": inference.version,
        "runtime": f"{getattr(model, 'runtime_name', '?')} {getattr(model, 'runtime_version', '?')}",
        "threads": args.threads, "filter": getattr(filter_, "revision", None),
        "threshold": getattr(filter_, "threshold", None), "queue": queue.capacity,
        "audio_pool_bytes": pool.bytes, "dry_run": args.dry_run})

    def serve(publisher: Any) -> int:
        notify("READY=1")
        return run_service(PublishingPipeline(queue, inference, publisher), worker, pool, stop,
                           seconds=args.minutes * 60, metrics_every_s=args.metrics_interval,
                           max_consecutive_errors=args.max_consecutive_errors,
                           heartbeat=lambda: notify("WATCHDOG=1"))

    if args.dry_run:
        return serve(StdoutPublisher())
    from ..messaging.client import MqttConnection, MqttSettings
    from ..messaging.detections import DetectionPublisher

    connect = connection_factory or (lambda: MqttConnection(MqttSettings.from_env(service="inference")))
    with connect() as connection:
        return serve(DetectionPublisher(connection))


if __name__ == "__main__":
    sys.exit(main())
