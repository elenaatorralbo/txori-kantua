"""Bounded RAM windows (#15): pool, queue, expiry, capture worker and soak.

Synthetic PCM only; the capture tests use in-process fake streams or the fake
arecord child process from ``fakes.py``. No microphone is opened.
"""

import threading
import tracemalloc

import numpy as np
import pytest
from fakes import fake_proc, tone_command

from txori_kantua.audio import soak
from txori_kantua.audio.birdnet import WINDOW_SAMPLES
from txori_kantua.audio.capture import (ArecordStream, CaptureConfig, CaptureError,
                                        CaptureStalled, DeviceUnavailable)
from txori_kantua.audio.listener import CaptureWorker, auto_device, model_config
from txori_kantua.audio.pipeline import (MAX_WINDOW_AGE_S, WINDOW_BYTES, Inference, Window,
                                         WindowPool, WindowQueue)
from txori_kantua.messaging.timestamps import parse_timestamp


class Clock:
    def __init__(self, now=1000.0): self.now = now
    def __call__(self): return self.now


def filled(pool, stamp='2026-11-17T10:00:00Z', at=0.0):
    window = pool.acquire()
    window.pcm[:] = b'\x01\x00' * WINDOW_SAMPLES
    window.observed_at, window.captured_at = stamp, at
    return window


# -- pool ---------------------------------------------------------------------

def test_pool_preallocates_and_never_allocates_more():
    pool = WindowPool(3)
    windows = [pool.acquire() for _ in range(3)]
    assert pool.acquire() is None and pool.stats['exhausted'] == 1
    assert len({id(w.pcm) for w in windows}) == 3
    assert all(len(w.pcm) == WINDOW_BYTES for w in windows)
    windows[0].release()
    again = pool.acquire()
    assert again is windows[0] and again.observed_at == '' and pool.bytes == 3 * WINDOW_BYTES


def test_release_wipes_and_double_release_does_not_duplicate_buffers():
    pool = WindowPool(2)
    window = filled(pool)
    window.release(); window.release()
    assert not any(window.pcm) and pool.available == 2
    a, b = pool.acquire(), pool.acquire()
    assert a is not b and pool.acquire() is None


def test_window_repr_never_contains_samples():
    window = Window(bytearray(b'\x7f\x7f' * 8), '2026-11-17T10:00:00Z')
    assert 'pcm' not in repr(window) and '\\x7f' not in repr(window)


@pytest.mark.parametrize('size', [0, 33, 2.0])
def test_pool_size_is_bounded(size):
    with pytest.raises(ValueError):
        WindowPool(size)


def test_pool_for_queue_covers_capture_analysis_and_queue():
    assert WindowPool.for_queue(WindowQueue(2)).size == 4


# -- queue --------------------------------------------------------------------

def test_overload_drops_oldest_and_returns_buffers_to_the_pool():
    queue = WindowQueue(2, clock=Clock(0.0))
    pool = WindowPool.for_queue(queue)
    first = filled(pool, '2026-11-17T10:00:00Z')
    queue.put(first)
    for i in range(1, 50):  # producer much faster than a consumer that never runs
        window = filled(pool, f'2026-11-17T10:00:{i % 60:02d}Z')
        queue.put(window)
        if i == 2:  # the third put evicts the first window: wiped and back in the pool
            assert not any(first.pcm) and first.observed_at == '2026-11-17T10:00:00Z'
        assert len(queue) <= 2 and pool.available >= 1
    assert queue.stats['dropped'] == 48 and queue.stats['captured'] == 50 and queue.max_depth == 2
    newest = [queue.pop().observed_at for _ in range(2)]
    assert newest == ['2026-11-17T10:00:48Z', '2026-11-17T10:00:49Z']


def test_stale_windows_expire_instead_of_being_analysed():
    clock = Clock(100.0)
    queue = WindowQueue(2, clock=clock)
    pool = WindowPool.for_queue(queue)
    old, fresh = filled(pool, at=100.0 - MAX_WINDOW_AGE_S - 0.1), filled(pool, at=100.0 - MAX_WINDOW_AGE_S)
    queue.put(old); queue.put(fresh)
    assert queue.pop() is fresh  # exactly at the limit is still analysed
    assert queue.stats['expired'] == 1 and not any(old.pcm) and pool.available == 3


def test_close_wipes_queue_and_later_puts():
    queue = WindowQueue(2)
    pool = WindowPool.for_queue(queue)
    queued = filled(pool, at=0)
    queue.put(queued); queue.close()
    late = filled(pool)
    queue.put(late)
    assert not any(queued.pcm) and not any(late.pcm) and pool.available == 4
    assert queue.stats['discarded_on_close'] == 1 and queue.stats['discarded_after_close'] == 1


def test_wrong_size_window_is_rejected_and_returned():
    pool = WindowPool(1)
    window = pool.acquire()
    window.pcm = bytearray(b'\x01' * 10)
    with pytest.raises(ValueError):
        WindowQueue().put(window)
    assert not any(window.pcm) and pool.available == 1


@pytest.mark.parametrize('kwargs', [{'capacity': 0}, {'capacity': 17}, {'max_age_s': 0},
                                    {'max_age_s': float('nan')}])
def test_queue_limits(kwargs):
    with pytest.raises(ValueError):
        WindowQueue(**kwargs)


def test_steady_overload_allocates_no_new_audio_memory():
    queue = WindowQueue(2, clock=Clock(0.0))
    pool = WindowPool.for_queue(queue)
    for _ in range(5):
        queue.put(filled(pool))
    tracemalloc.start()
    try:
        before = tracemalloc.take_snapshot()
        for _ in range(500):
            queue.put(filled(pool))
            if _ % 7 == 0:
                queue.pop().release()
        growth = sum(s.size_diff for s in tracemalloc.take_snapshot().compare_to(before, 'filename'))
    finally:
        tracemalloc.stop()
    assert growth < WINDOW_BYTES // 4  # far below one window: buffers are reused


# -- inference reuses its float buffer -------------------------------------------

class Model:
    def __init__(self): self.seen = []
    def version(self): return 'synthetic'
    def predict(self, samples):
        self.seen.append((id(samples), float(samples[0])))
        return np.array([0.0])
    def top(self, scores, **kw): return []


class Accept:
    def accepts(self, candidate, day): return True


def test_inference_converts_into_one_reused_buffer_and_returns_window():
    model = Model()
    engine = Inference(model, Accept(), 'station-01')
    pool = WindowPool(2)
    for _ in range(3):
        window = filled(pool)
        assert engine.process(window) == []
        assert not any(window.pcm)
    assert len({ident for ident, _ in model.seen}) == 1
    assert model.seen[0][1] == pytest.approx(1 / 32768)
    assert not engine._samples.any() and pool.available == 2
    assert engine.stats['processed'] == 3 and engine.stats['empty'] == 3


# -- capture worker -------------------------------------------------------------

class FakeStream:
    """In-process stand-in for ArecordStream following a script of outcomes."""

    def __init__(self, config, script, log):
        self.config, self.script, self.log = config, script, log
        self.overruns = 0
        self.closed = False

    def start(self):
        outcome = self.script.pop(0) if self.script else 'ok'
        if outcome == 'open-fails':
            raise DeviceUnavailable('cannot start capture')
        self.log.append(('start', self.config.device))

    def read_window(self, buffer):
        outcome = self.script.pop(0) if self.script else 'ok'
        buffer[:2] = b'\x7f\x7f'  # partial data before any failure
        if outcome == 'unplug':
            raise DeviceUnavailable('No such device')
        if outcome == 'stall':
            raise CaptureStalled('no audio for 2.0 s')
        if outcome == 'error':
            raise CaptureError('odd')
        if outcome == 'overrun':
            self.overruns += 1
        if outcome == 'stop':
            self.stop.set()
        buffer[:] = b'\x01\x00' * (len(buffer) // 2)
        return buffer

    def close(self):
        self.closed = True
        self.log.append(('close', self.config.device))


def worker_with(script, *, queue=None, stop=None, devices=None, wall=None):
    log, stop = [], stop or threading.Event()
    queue = queue or WindowQueue(2, clock=Clock(0.0))
    pool = WindowPool.for_queue(queue)
    streams = []

    def factory(config):
        stream = FakeStream(config, script, log)
        stream.stop = stop
        streams.append(stream)
        return stream

    names = iter(devices or ['hw:CARD=Device,DEV=0'] * 100)
    worker = CaptureWorker(lambda: next(names), pool, queue, stream_factory=factory,
                           backoff_s=(0.0,), wall_clock=wall or (lambda: 1_794_909_603.0),
                           monotonic=lambda: 0.0)
    return worker, queue, pool, stop, streams, log


def test_worker_stamps_window_start_in_utc_and_queues_it():
    worker, queue, pool, stop, *_ = worker_with(['ok', 'ok', 'stop'])
    worker.run(stop)
    window = queue.pop()
    # The window ended at the wall-clock time of the read; it started 3 s earlier.
    assert window.observed_at == '2026-11-17T10:00:00.000Z'
    assert parse_timestamp(window.observed_at).tzinfo is not None
    assert worker.stats['windows'] == 2 and worker.stats['sessions'] == 1


def test_unplug_wipes_partial_window_reconnects_and_rescans_device():
    devices = ['hw:CARD=Device,DEV=0', 'plughw:CARD=Device,DEV=0']
    worker, queue, pool, stop, streams, log = worker_with(
        ['ok', 'ok', 'unplug', 'ok', 'ok', 'stop'], devices=devices)
    worker.run(stop)
    assert [d for event, d in log if event == 'start'] == devices
    assert all(s.closed for s in streams)
    assert worker.stats['device_errors'] == 1 and worker.stats['reconnects'] == 1
    assert worker.last_error == 'DeviceUnavailable: No such device'
    assert worker.stats['windows'] == 3  # one before the unplug, two after
    queue.close()
    assert pool.available == pool.size  # the partial window went back wiped


@pytest.mark.parametrize('failure,counter', [('stall', 'stalls'), ('error', 'capture_errors')])
def test_other_capture_failures_are_counted_separately(failure, counter):
    worker, queue, pool, stop, *_ = worker_with(['ok', failure, 'ok', 'stop'])
    worker.run(stop)
    assert worker.stats[counter] == 1 and worker.stats['reconnects'] == 1


def test_open_failures_back_off_until_the_device_returns():
    pauses = []

    class RecordingStop(threading.Event):
        def wait(self, timeout=None):
            pauses.append(timeout)
            return super().wait(0)

    stop = RecordingStop()
    worker, queue, pool, _, *_ = worker_with(['open-fails', 'open-fails', 'ok', 'stop'], stop=stop)
    worker._backoff = (1.0, 2.0, 5.0)
    worker.run(stop)
    assert worker.stats['open_failures'] == 2 and worker.stats['windows'] == 1
    assert pauses == [1.0, 2.0]  # grows while nothing is captured


def test_missing_device_is_an_open_failure_not_a_crash(tmp_path):
    asound = fake_proc(tmp_path, cards=' 0 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0\n')
    with pytest.raises(DeviceUnavailable):
        auto_device(asound)
    stop = threading.Event()
    queue = WindowQueue()
    worker = CaptureWorker(lambda: auto_device(asound), WindowPool.for_queue(queue), queue,
                           backoff_s=(0.0,))
    calls = []

    def stop_after_three(timeout=None):
        calls.append(timeout)
        if len(calls) == 3:
            stop.set()
        return stop.is_set()

    stop.wait = stop_after_three
    worker.run(stop)
    assert worker.stats['open_failures'] == 3 and worker.stats['windows'] == 0


def test_auto_device_prefers_native_format(tmp_path):
    assert auto_device(fake_proc(tmp_path)) == 'hw:CARD=Device,DEV=0'


def test_overruns_survive_reconnections():
    worker, queue, pool, stop, *_ = worker_with(['ok', 'overrun', 'unplug', 'ok', 'overrun', 'stop'])
    worker.run(stop)
    assert worker.metrics()['overruns'] == 2


def test_model_config_matches_birdnet_input():
    config = model_config('hw:CARD=Device,DEV=0')
    assert (config.rate, config.channels, config.sample_format) == (48000, 1, 'S16_LE')
    assert config.window_bytes == WINDOW_BYTES


def test_worker_with_real_subprocess_capture():
    """Fake arecord child process at 48 kHz: the real pipe/readv path."""
    stop = threading.Event()
    queue = WindowQueue(2)
    pool = WindowPool.for_queue(queue)
    factory = lambda config: ArecordStream(config, command=tone_command(rate=48000))  # noqa: E731
    worker = CaptureWorker('fake', pool, queue, stream_factory=factory, backoff_s=(0.0,))
    thread = threading.Thread(target=worker.run, args=(stop,))
    thread.start()
    try:
        window = None
        for _ in range(200):
            window = queue.pop()
            if window is not None:
                break
            stop.wait(0.05)
        assert window is not None and any(window.pcm)
        window.release()
    finally:
        stop.set()
        thread.join(timeout=10)
        queue.close()
    assert not thread.is_alive() and pool.available == pool.size


# -- soak harness ---------------------------------------------------------------

def paced_factory(delay_s):
    """Fake stream delivering one window every ``delay_s`` seconds."""
    def factory(config):
        stream = FakeStream(config, [], [])
        stream.stop = threading.Event()
        original = stream.read_window

        def read_window(buffer):
            threading.Event().wait(delay_s)
            return original(buffer)

        stream.read_window = read_window
        return stream
    return factory


def test_soak_with_slow_consumer_drops_and_stays_bounded():
    consumer = soak.LevelConsumer(delay_s=0.05)
    result = soak.run_soak('fake', 1.0, consumer=consumer, stream_factory=paced_factory(0.005),
                           sample_every_s=0.1, log_every_s=0.5)
    assert result.queue.get('dropped', 0) > 0
    assert result.queue_max_depth <= 2 and result.pool_available_at_end == result.pool_size
    assert result.balanced and result.capture['windows'] > consumer.stats['processed']
    assert result.rss_samples


def test_soak_accounting_detects_a_missing_window():
    result = soak.SoakResult(seconds=1, capture={'windows': 5}, queue={'captured': 5, 'dropped': 1},
                             consumer={'processed': 3}, pool_size=4, pool_bytes=4 * WINDOW_BYTES,
                             pool_available_at_end=4, queue_capacity=2, queue_max_depth=2)
    assert not result.balanced
    result.consumer['errors'] = 1
    assert result.balanced


def test_soak_report_end_to_end(tmp_path, capsys):
    code = soak.main(['--seconds', '1', '--warmup', '0', '--scan', str(tmp_path)],
                     stream_factory=paced_factory(0.01), device_resolver=lambda: 'fake')
    out = capsys.readouterr().out
    assert code == 0, out
    assert '| Run creates no audio on disk | PASS |' in out
    assert 'balanced' in out and 'rerun with `--consumer-delay 4.5`' in out


def test_soak_report_fails_when_audio_appears(tmp_path, capsys):
    from txori_kantua.privacy.audit import synthetic_wav

    def leaky(config):
        (tmp_path / 'leak.wav').write_bytes(synthetic_wav())
        return paced_factory(0.01)(config)

    code = soak.main(['--seconds', '0.5', '--warmup', '0', '--scan', str(tmp_path)],
                     stream_factory=leaky, device_resolver=lambda: 'fake')
    assert code == 1
    assert '| Run creates no audio on disk | FAIL |' in capsys.readouterr().out


def test_soak_rejects_bad_arguments(capsys):
    assert soak.main(['--seconds', '0']) == 2
