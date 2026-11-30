"""Bounded RAM windows and normalized BirdNET detection events (#15–18).

Memory bound (ADR 0006): every audio buffer comes from a :class:`WindowPool`
allocated once at start-up, so the amount of audio in RAM is fixed by
configuration and does not depend on load. With the default queue of two
windows the pool holds four 288 000-byte buffers (one being filled by capture,
one being analysed, two waiting), plus one reused float32 copy in
:class:`Inference`: about 1.7 MB in total.

A window leaves the queue in one of four ways, each one counted:

* analysed by inference (``Inference.stats['processed']`` or ``['errors']``);
* ``dropped``: the queue was full, so the **oldest** window was discarded;
* ``expired``: it waited longer than ``max_age_s`` (10 s), so it is discarded
  instead of being analysed late;
* wiped on ``close()`` at shutdown (``discarded_on_close``; a window that
  capture finishes after ``close()`` is wiped as ``discarded_after_close``).

In every case the buffer is zeroed and returned to the pool. Zeroing is not
secure erasure (see ADR 0006, section 3); it keeps stale audio from being
analysed or kept around by mistake.
"""
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from datetime import timedelta
from threading import Lock
import math
import time

import numpy as np

from .birdnet import MODEL_NAME, WINDOW_SAMPLES
from ..messaging.events import new_detection, stable_event_id
from ..messaging.timestamps import parse_timestamp

#: 3 s of mono 48 kHz S16_LE: the only format the queue accepts.
WINDOW_BYTES = WINDOW_SAMPLES * 2
#: ADR 0006: a window is never analysed more than 10 s after it was captured.
MAX_WINDOW_AGE_S = 10.0
_ZEROS = bytes(WINDOW_BYTES)


@dataclass(eq=False)
class Window:
    """One 3 s window. ``repr`` never shows the samples (logs, tracebacks)."""
    pcm: bytearray = field(repr=False)
    observed_at: str
    #: ``time.monotonic()`` when the window was complete; used for expiry.
    captured_at: float = field(default_factory=time.monotonic)
    pool: 'WindowPool | None' = field(default=None, repr=False, compare=False)

    def clear(self):
        # Same-length slice assignment overwrites in place: no reallocation.
        self.pcm[:] = _ZEROS if len(self.pcm) == WINDOW_BYTES else bytes(len(self.pcm))

    def release(self):
        """Wipe the samples and give the buffer back to its pool, if any."""
        self.clear()
        if self.pool is not None:
            self.pool._give_back(self)


class WindowPool:
    """Fixed set of pre-allocated window buffers, reused for the whole run.

    ``acquire`` never allocates: when every buffer is in use it returns
    ``None`` and counts ``exhausted``, and the caller skips that window.
    """

    def __init__(self, size):
        if type(size) is not int or not 1 <= size <= 32:
            raise ValueError('pool size must be between 1 and 32')
        self.size = size
        self._windows = [Window(bytearray(WINDOW_BYTES), '', 0.0, self) for _ in range(size)]
        self._free = deque(self._windows)
        self._lock = Lock()
        self.stats = Counter()

    @classmethod
    def for_queue(cls, queue):
        """One buffer being captured, one being analysed, ``capacity`` waiting."""
        return cls(queue.capacity + 2)

    @property
    def bytes(self):
        return self.size * WINDOW_BYTES

    @property
    def available(self):
        with self._lock:
            return len(self._free)

    def acquire(self):
        with self._lock:
            if not self._free:
                self.stats['exhausted'] += 1
                return None
            window = self._free.popleft()
        window.observed_at = ''
        window.captured_at = 0.0
        return window

    def _give_back(self, window):
        with self._lock:
            # Releasing twice must not let two owners share one buffer.
            if not any(window is free for free in self._free):
                self._free.append(window)


class WindowQueue:
    """Drop the oldest window on overload; never analyse a stale one.

    Thread-safe: the capture thread calls :meth:`put`, the inference worker
    :meth:`pop`. ``max_depth`` records the deepest the queue has been.
    """

    def __init__(self, capacity=2, *, max_age_s=MAX_WINDOW_AGE_S, clock=time.monotonic):
        if type(capacity) is not int or not 1 <= capacity <= 16:
            raise ValueError('capacity must be between 1 and 16')
        if not math.isfinite(max_age_s) or not 0 < max_age_s <= 60:
            raise ValueError('max_age_s must be in (0, 60] seconds')
        self.capacity = capacity
        self.max_age_s = max_age_s
        self._clock = clock
        self._queue = deque()
        self._lock = Lock()
        self._closed = False
        self.max_depth = 0
        self.stats = Counter()

    def __len__(self):
        with self._lock:
            return len(self._queue)

    def put(self, window):
        if len(window.pcm) != WINDOW_BYTES:
            window.release()
            raise ValueError('requires 3 seconds of mono 48 kHz S16_LE')
        with self._lock:
            if self._closed:
                window.release()
                self.stats['discarded_after_close'] += 1
                return
            if len(self._queue) == self.capacity:
                self._queue.popleft().release()
                self.stats['dropped'] += 1
            self._queue.append(window)
            self.stats['captured'] += 1
            self.max_depth = max(self.max_depth, len(self._queue))

    def pop(self):
        """Oldest window that is still fresh, or ``None``."""
        with self._lock:
            while self._queue:
                window = self._queue.popleft()
                if self._clock() - window.captured_at <= self.max_age_s:
                    return window
                window.release()
                self.stats['expired'] += 1
            return None

    def close(self):
        with self._lock:
            self._closed = True
            while self._queue:
                self._queue.popleft().release()
                self.stats['discarded_on_close'] += 1


#: Lowest score treated as a candidate at all (BirdNET-Analyzer's default
#: ``min_conf``). Only candidates at or above it reach the filter and its
#: accepted/rejected counters; the filter applies the real threshold (#17).
CANDIDATE_FLOOR = 0.1
#: At most this many species per window are considered (multi-label output).
MAX_CANDIDATES = 10
#: Confidence is published with 4 decimals: the model is not more precise
#: than that, and rounding keeps events byte-identical between runs.
CONFIDENCE_DECIMALS = 4
#: ADR 0001 viability rule: p95 inference latency per 3 s window.
LATENCY_BUDGET_S = 1.0
WINDOW_DURATION = timedelta(seconds=3)


def normalize_confidence(score):
    """Model score as a plain float in [0, 1] with 4 decimals.

    Non-finite scores are returned unchanged so that the filter rejects them
    explicitly (``invalid_score``) instead of being hidden as 0 or 1.
    """
    score = float(score)
    if not math.isfinite(score):
        return score
    return min(1.0, max(0.0, round(score, CONFIDENCE_DECIMALS)))


def percentile(values, q):
    return float(np.percentile(np.asarray(values, dtype=np.float64), q)) if values else float('nan')


class Inference:
    """Turns one window into zero or more validated v1 detection events.

    The model is loaded once by the caller and reused for every window. A
    window ends in exactly one of these counters:

    * ``processed``: the model ran; of those, ``empty`` produced no event;
    * ``errors``: it failed, split into ``input_errors`` (bad window or
      timestamp) and ``model_errors`` (the model raised or returned
      non-finite scores). A failure is never reported as "no bird".
    """

    def __init__(self, model, filter, station_id, *, candidate_floor=None,
                 max_candidates=MAX_CANDIDATES, latency_budget_s=LATENCY_BUDGET_S,
                 latency_samples=1000, clock=time.perf_counter):
        self.model, self.filter, self.station_id = model, filter, station_id
        self.version = model.version()  # hash model once, not once per window
        self.candidate_floor = (getattr(filter, 'candidate_floor', CANDIDATE_FLOOR)
                                if candidate_floor is None else candidate_floor)
        if not 0 <= self.candidate_floor <= 1 or not 1 <= max_candidates <= 100:
            raise ValueError('candidate_floor must be in [0, 1] and max_candidates in [1, 100]')
        self.max_candidates = max_candidates
        self.latency_budget_s = latency_budget_s
        self.latencies_s = deque(maxlen=latency_samples)
        self._clock = clock
        self.stats = Counter()
        # Reused float32 copy of the window: no new array per window (ADR 0006).
        self._samples = np.zeros(WINDOW_SAMPLES, dtype=np.float32)

    def _to_float(self, pcm):
        values = np.frombuffer(pcm, dtype='<i2')
        try:
            if values.size != WINDOW_SAMPLES:
                raise ValueError(f'window has {values.size} samples; expected {WINDOW_SAMPLES}')
            np.multiply(values, 1 / 32768, out=self._samples, casting='unsafe')
        finally:
            del values  # release the view so the buffer can be wiped
        return self._samples

    def process(self, window):
        try:
            try:
                samples = self._to_float(window.pcm)
                start = parse_timestamp(window.observed_at)
            except Exception:
                self.stats['input_errors'] += 1
                raise
            began = self._clock()
            try:
                scores = self.model.predict(samples)
            except Exception:
                self.stats['model_errors'] += 1
                raise
            elapsed = self._clock() - began
            self.latencies_s.append(elapsed)
            if elapsed > self.latency_budget_s:
                self.stats['over_budget'] += 1
            events = []
            candidates = self.model.top(scores, k=self.max_candidates,
                                        min_confidence=self.candidate_floor, species_only=True)
            for candidate in candidates:
                candidate = replace(candidate, confidence=normalize_confidence(candidate.confidence))
                if self.filter.accepts(candidate, start.date()):
                    events.append(new_detection(station_id=self.station_id,
                        scientific_name=candidate.scientific_name, confidence=candidate.confidence,
                        observed_at=start, window_end=start + WINDOW_DURATION,
                        model_name=MODEL_NAME, model_version=self.version,
                        event_id=stable_event_id(self.station_id, window.observed_at,
                                                 candidate.scientific_name, self.version)))
            self.stats['processed'] += 1
            self.stats['candidates'] += len(candidates)
            self.stats['detections'] += len(events)
            if not events: self.stats['empty'] += 1
            return events
        except Exception:
            self.stats['errors'] += 1
            raise
        finally:
            self._samples.fill(0)
            window.release()

    def latency(self):
        """p50/p95/max of the last ``latency_samples`` windows, in seconds."""
        values = list(self.latencies_s)
        return {'windows': len(values), 'p50_s': percentile(values, 50),
                'p95_s': percentile(values, 95), 'max_s': max(values, default=float('nan')),
                'budget_s': self.latency_budget_s,
                'within_budget': bool(values) and percentile(values, 95) <= self.latency_budget_s}


class PublishingPipeline:
    """Single worker connecting bounded audio windows to the metadata publisher.

    The capture producer feeds WindowQueue. MQTT and model lifetimes belong to
    the caller. Stop capture before shutdown; unprocessed PCM is wiped on exit.
    """

    def __init__(self, windows, inference, publisher):
        self.windows, self.inference, self.publisher = windows, inference, publisher

    def step(self):
        self.publisher.flush()
        window = self.windows.pop()
        if window is None:
            return []
        events = self.inference.process(window)
        for event in events:
            self.publisher.publish_event(event)
        return events

    def run(self, stop, *, poll_interval=.1):
        if not math.isfinite(poll_interval) or not 0 < poll_interval <= 1:
            raise ValueError('poll_interval must be in (0, 1] seconds')
        try:
            while not stop.is_set():
                self.step()
                stop.wait(poll_interval)
        finally:
            self.windows.close()
