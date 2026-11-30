"""Continuous capture into pooled RAM windows (issue #15, ADR 0006).

:class:`CaptureWorker` runs in its own thread. It takes a buffer from the
:class:`~txori_kantua.audio.pipeline.WindowPool`, lets ``arecord`` fill it
with exactly 3 s of 48 kHz mono S16_LE audio (BirdNET's input), stamps the
window with its UTC start and hands it to the
:class:`~txori_kantua.audio.pipeline.WindowQueue`. Inference consumes the
queue in another thread.

Failure handling, all without temporary files:

* device missing, unplugged or busy (``DeviceUnavailable``), or no data for
  the stall timeout (``CaptureStalled``): the partial buffer is wiped and
  returned, ``arecord`` is stopped, and the worker reopens the device after a
  growing pause (1, 2, 5, 10, then every 30 s). The device is looked up again
  on every attempt, so re-plugging the USB interface is picked up.
* no free buffer in the pool (inference holds them all): the window is
  skipped and counted. With ``WindowPool.for_queue`` this cannot happen.

Counters are numbers about the capture, never samples (``stats``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .capture import ArecordStream, CaptureConfig, CaptureError, CaptureStalled, DeviceUnavailable
from .devices import PROC_ASOUND, choose_device, usb_capture_cards
from .pipeline import WINDOW_BYTES, WindowPool, WindowQueue
from ..messaging.timestamps import format_timestamp

log = logging.getLogger("txori_kantua.audio.listener")

#: Pause before each reconnection attempt; the last value repeats.
BACKOFF_S = (1.0, 2.0, 5.0, 10.0, 30.0)
WINDOW_SECONDS = 3.0
MODEL_RATE, MODEL_CHANNELS, MODEL_FORMAT = 48_000, 1, "S16_LE"


def auto_device(proc_root: Path = PROC_ASOUND) -> str:
    """ALSA name of the first USB capture card, delivering BirdNET's format.

    ``hw:`` when the card supports 48 kHz mono S16_LE natively, otherwise
    ``plughw:`` so ALSA converts rate, channels and sample format.

    :raises DeviceUnavailable: no USB capture card is present.
    """
    cards = usb_capture_cards(proc_root)
    if not cards:
        raise DeviceUnavailable("no USB capture device found in /proc/asound")
    device, _converted = choose_device(cards[0], MODEL_RATE, MODEL_CHANNELS, MODEL_FORMAT)
    return device


def model_config(device: str, stall_timeout_s: float = 2.0) -> CaptureConfig:
    """Capture configuration matching the model input exactly."""
    return CaptureConfig(device=device, rate=MODEL_RATE, channels=MODEL_CHANNELS,
                         sample_format=MODEL_FORMAT, window_seconds=WINDOW_SECONDS,
                         stall_timeout_s=stall_timeout_s)


class CaptureWorker:
    """Fills pooled windows from the microphone until ``stop`` is set.

    :param device: ALSA device name, or a callable returning one (called on
        every (re)connection; it may raise ``DeviceUnavailable``).
    :param stream_factory: builds the capture stream; tests inject fakes.
    """

    def __init__(
        self,
        device: str | Callable[[], str],
        pool: WindowPool,
        queue: WindowQueue,
        *,
        stall_timeout_s: float = 2.0,
        stream_factory: Callable[[CaptureConfig], ArecordStream] = ArecordStream,
        backoff_s: tuple[float, ...] = BACKOFF_S,
        wall_clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not backoff_s or any(not 0 <= b <= 300 for b in backoff_s):
            raise ValueError("backoff values must be between 0 and 300 s")
        self._device = device if callable(device) else (lambda: device)
        self.pool, self.queue = pool, queue
        self.stall_timeout_s = stall_timeout_s
        self._factory = stream_factory
        self._backoff = backoff_s
        self._wall, self._mono = wall_clock, monotonic
        self.stats: Counter[str] = Counter()
        self.device: str | None = None
        self.last_error: str | None = None
        self._stream: ArecordStream | None = None

    # The stream's own overrun counter restarts with every arecord process.
    @property
    def overruns(self) -> int:
        current = self._stream.overruns if self._stream is not None else 0
        return self.stats["overruns_closed_streams"] + current

    def run(self, stop: threading.Event) -> None:
        failures = 0
        while not stop.is_set():
            got_window = self._session(stop)
            if stop.is_set():
                break
            if got_window:
                failures = 0
            pause = self._backoff[min(failures, len(self._backoff) - 1)]
            if not got_window:
                failures += 1
            self.stats["reconnects"] += 1
            log.info("capture reconnecting in %.0f s", pause,
                     extra={"error": self.last_error, "reconnects": self.stats["reconnects"]})
            stop.wait(pause)

    def _session(self, stop: threading.Event) -> bool:
        """One ``arecord`` process. Returns whether it delivered any window."""
        delivered = False
        try:
            self.device = self._device()
            stream = self._factory(model_config(self.device, self.stall_timeout_s))
            if stream.config.window_bytes != WINDOW_BYTES:
                raise ValueError("capture window does not match the model input")
            stream.start()
        except CaptureError as exc:
            self._failed("open_failures", exc)
            return False
        self._stream = stream
        self.stats["sessions"] += 1
        try:
            while not stop.is_set():
                window = self.pool.acquire()
                if window is None:
                    # Every buffer is busy: read into nothing would block the
                    # device; wait briefly instead and let arecord buffer.
                    self.stats["pool_exhausted"] += 1
                    stop.wait(0.05)
                    continue
                try:
                    stream.read_window(window.pcm)
                except BaseException:
                    window.release()
                    raise
                end = self._wall()
                window.captured_at = self._mono()
                start = datetime.fromtimestamp(end, timezone.utc) - timedelta(seconds=WINDOW_SECONDS)
                window.observed_at = format_timestamp(start)
                self.queue.put(window)
                self.stats["windows"] += 1
                delivered = True
        except CaptureStalled as exc:
            self._failed("stalls", exc)
        except DeviceUnavailable as exc:
            self._failed("device_errors", exc)
        except CaptureError as exc:
            self._failed("capture_errors", exc)
        finally:
            self.stats["overruns_closed_streams"] += stream.overruns
            self._stream = None
            stream.close()
        return delivered

    def _failed(self, counter: str, exc: Exception) -> None:
        self.stats[counter] += 1
        # The message comes from arecord's stderr or our own text: no samples.
        self.last_error = f"{type(exc).__name__}: {exc}"
        log.warning("capture interrupted", extra={"reason": counter, "error": self.last_error})

    def metrics(self) -> dict[str, int]:
        # Called from other threads: dict() copies in one step, a Python loop
        # over items() could see the capture thread add a counter mid-way.
        values = dict(self.stats)
        values.pop("overruns_closed_streams", None)
        values["overruns"] = self.overruns
        return values
