"""Degraded operation of ingest (issue #26): low disk and long storage outages."""
import threading
import time
from types import SimpleNamespace

import pytest
from txori_kantua import ingest
from txori_kantua.ingest import DISK_CHECK_SECONDS, Ingestor
from txori_kantua.messaging.contracts import encode
from txori_kantua.messaging.events import new_detection, new_environment, new_health, reading, stable_event_id
from txori_kantua.storage import Store

GB = 1024 ** 3


class Client:
    def __init__(self): self.acks = []
    def ack(self, mid, qos): self.acks.append(mid)


def environment(i):
    return ('environment', new_environment(station_id='station-01', observed_at=f'2026-11-17T10:{i // 60:02d}:{i % 60:02d}Z',
            readings={'temperature': reading(20, 'degC')}, event_id=stable_event_id('env', i)))


def detection(i):
    return ('detection', new_detection(station_id='station-01', scientific_name='Turdus merula', confidence=.8,
            observed_at=f'2026-11-17T11:00:{i:02d}Z', window_end=f'2026-11-17T11:00:{i + 3:02d}Z',
            model_name='BirdNET', model_version='synthetic-test', event_id=stable_event_id('det', i)))


def health(i):
    return ('health', new_health(station_id='station-01', services={'ingest': 'healthy'},
            observed_at=f'2026-11-17T12:00:{i:02d}Z', event_id=stable_event_id('health', i)))


TOPIC = {'environment': 'environment', 'detection': 'detections', 'health': 'health'}


def message(mid, kind_event):
    kind, event = kind_event
    return SimpleNamespace(topic=f'txori/v1/station-01/{TOPIC[kind]}', qos=1, mid=mid,
                           payload=encode(kind, event))


def drain(consumer, client, expected_acks, timeout=5):
    """Run the worker until `expected_acks` messages have been acknowledged."""
    stop = threading.Event()
    worker = threading.Thread(target=consumer.work, args=(client, stop))
    worker.start()
    try:
        deadline = time.monotonic() + timeout
        while len(client.acks) < expected_acks and time.monotonic() < deadline:
            time.sleep(.01)
    finally:
        stop.set(); worker.join(timeout=5)


def stored(path):
    store = Store(path)
    try:
        return dict(store.db.execute('SELECT kind, count(*) FROM events GROUP BY kind').fetchall())
    finally:
        store.close()


# -- low disk --------------------------------------------------------------------

def test_low_disk_keeps_detections_and_sheds_environment_and_health(tmp_path):
    client = Client()
    consumer = Ingestor(tmp_path / 'db', free_bytes=lambda: 1 * GB, min_free_bytes=2 * GB)
    batch = [environment(0), detection(0), health(0), environment(1), detection(1)]
    for mid, item in enumerate(batch, 1):
        consumer.receive(client, None, message(mid, item))
    drain(consumer, client, len(batch))
    assert sorted(client.acks) == [1, 2, 3, 4, 5], 'shed messages are acknowledged, not redelivered forever'
    assert consumer.low_disk and consumer.stats['shed'] == 3 and consumer.stats['inserted'] == 2
    assert stored(tmp_path / 'db') == {'detection': 2}


def test_with_enough_space_nothing_is_shed(tmp_path):
    client = Client()
    consumer = Ingestor(tmp_path / 'db', free_bytes=lambda: 10 * GB, min_free_bytes=2 * GB)
    for mid, item in enumerate([environment(0), health(0), detection(0)], 1):
        consumer.receive(client, None, message(mid, item))
    drain(consumer, client, 3)
    assert not consumer.low_disk and consumer.stats['shed'] == 0
    assert stored(tmp_path / 'db') == {'environment': 1, 'health': 1, 'detection': 1}


def test_low_disk_mode_ends_when_space_comes_back():
    free, now = [1 * GB], [0.0]
    consumer = Ingestor('unused', free_bytes=lambda: free[0], min_free_bytes=2 * GB, clock=lambda: now[0])
    assert consumer.check_disk() is True
    free[0] = 5 * GB
    assert consumer.check_disk() is True, 'not measured again before DISK_CHECK_SECONDS'
    now[0] += DISK_CHECK_SECONDS
    assert consumer.check_disk() is False


def test_a_failing_disk_probe_keeps_the_previous_mode():
    answers = iter([1 * GB, OSError('statvfs failed')])
    now = [0.0]

    def probe():
        value = next(answers)
        if isinstance(value, Exception): raise value
        return value

    consumer = Ingestor('unused', free_bytes=probe, min_free_bytes=2 * GB, clock=lambda: now[0])
    assert consumer.check_disk() is True
    now[0] += DISK_CHECK_SECONDS
    assert consumer.check_disk() is True


def test_without_a_probe_low_disk_mode_never_starts(tmp_path):
    assert Ingestor(tmp_path / 'db').check_disk() is False
    with pytest.raises(ValueError):
        Ingestor(tmp_path / 'db', min_free_bytes=-1)


# -- long storage outage --------------------------------------------------------------

def test_storage_outage_keeps_memory_bounded_and_nothing_is_acknowledged(tmp_path):
    """5,000 messages arrive while storage is down: at most `capacity` stay in memory."""
    client = Client()
    consumer = Ingestor(tmp_path / 'db', capacity=100)
    for mid in range(1, 5001):
        consumer.receive(client, None, message(mid, environment(mid % 3000)))
    assert consumer.pending.qsize() == 100
    assert consumer.stats['queue_full'] == 4900 and consumer.reconnect.is_set()
    assert client.acks == [], 'nothing is acknowledged before it is stored'


def test_after_the_outage_redelivered_messages_are_stored_once(tmp_path, monkeypatch):
    """Storage fails, then comes back; the broker redelivers everything (QoS 1)."""
    real_store = Store
    failing = {'left': 3}

    class Flaky:
        def __init__(self, path): self.real = real_store(path)
        def insert(self, kind, event):
            if failing['left']:
                failing['left'] -= 1
                raise OSError('database or disk is full')
            return self.real.insert(kind, event)
        def maintain(self): pass
        def refresh_projections(self): return []
        def close(self): self.real.close()

    monkeypatch.setattr(ingest, 'Store', Flaky)
    monkeypatch.setattr(ingest.time, 'monotonic', time.monotonic)
    client = Client()
    consumer = Ingestor(tmp_path / 'db')
    batch = [environment(i) for i in range(5)] + [detection(i) for i in range(5)]
    for mid, item in enumerate(batch + batch, 1):  # every message delivered twice
        consumer.receive(client, None, message(mid, item))
    drain(consumer, client, 20, timeout=20)
    assert len(client.acks) == 20
    assert consumer.stats['storage_errors'] == 3
    assert consumer.stats['inserted'] == 10 and consumer.stats['duplicates'] == 10
    assert stored(tmp_path / 'db') == {'environment': 5, 'detection': 5}
