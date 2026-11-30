"""BirdNET inference and normalized detections (#16).

Fake models and synthetic PCM by default. Tests marked ``model`` use the real
BirdNET files (TXORI_BIRDNET_MODEL_DIR) and the cached authorised corpus.
"""

import io
import json
import math
import os
import threading
from pathlib import Path

import numpy as np
import pytest
from test_bounded_windows import FakeStream, filled

from txori_kantua.audio import corpus, detect, service, soak
from txori_kantua.audio.birdnet import (WINDOW_SAMPLES, BirdNet, Candidate, Label, find_model,
                                        load_labels)
from txori_kantua.audio.filtering import ConfidenceFilter
from txori_kantua.audio.listener import CaptureWorker
from txori_kantua.audio.pipeline import (CANDIDATE_FLOOR, Inference, PublishingPipeline, WindowPool,
                                         WindowQueue, normalize_confidence)
from txori_kantua.messaging.contracts import validate

STAMP = '2026-11-17T10:00:00Z'


class Model:
    """Fake model: fixed candidates, records how ``top`` was called."""

    def __init__(self, candidates=(('Turdus merula', 0.87654),), fail=False):
        self.candidates, self.fail, self.calls = candidates, fail, []

    def version(self): return 'GLOBAL_6K_V2.4-fp32+sha256.0123456789ab'

    def predict(self, samples):
        if self.fail:
            raise ValueError('model returned non-finite scores')
        return np.array([score for _, score in self.candidates], dtype=np.float32)

    def top(self, scores, *, k, min_confidence, species_only):
        self.calls.append((k, min_confidence, species_only))
        found = [Candidate(i, name, name, float(scores[i])) for i, (name, _) in enumerate(self.candidates)
                 if scores[i] >= min_confidence]
        return sorted(found, key=lambda c: -c.confidence)[:k]


def window(stamp=STAMP):
    return filled(WindowPool(1), stamp)


# -- normalisation ----------------------------------------------------------------

@pytest.mark.parametrize('raw,expected', [(0.876543, 0.8765), (0.99996, 1.0), (1.2, 1.0), (-0.1, 0.0),
                                          (np.float32(0.5), 0.5), (0, 0.0)])
def test_confidence_is_a_rounded_plain_float_in_unit_interval(raw, expected):
    value = normalize_confidence(raw)
    assert value == expected and type(value) is float


def test_non_finite_confidence_is_not_hidden():
    assert math.isnan(normalize_confidence(float('nan')))


# -- inference --------------------------------------------------------------------

def test_events_are_normalized_valid_and_carry_the_model_version():
    engine = Inference(Model(), ConfidenceFilter(0.5), 'station-01')
    (event,) = engine.process(window())
    validate('detection', event)
    assert event['confidence'] == 0.8765
    assert event['model'] == {'name': 'BirdNET', 'version': 'GLOBAL_6K_V2.4-fp32+sha256.0123456789ab'}
    assert (event['observed_at'], event['window_end']) == ('2026-11-17T10:00:00.000Z', '2026-11-17T10:00:03.000Z')
    assert event['species'] == {'scientific_name': 'Turdus merula'}


def test_several_species_in_one_window_are_separate_events_with_stable_ids():
    model = Model((('Turdus merula', 0.9), ('Parus major', 0.7), ('Sylvia atricapilla', 0.05)))
    first = Inference(model, ConfidenceFilter(0.5), 'station-01').process(window())
    again = Inference(model, ConfidenceFilter(0.5), 'station-01').process(window())
    assert [e['species']['scientific_name'] for e in first] == ['Turdus merula', 'Parus major']
    assert first == again and len({e['event_id'] for e in first}) == 2


def test_candidate_floor_and_limit_are_passed_to_the_model():
    model = Model((('Turdus merula', 0.3),))
    engine = Inference(model, ConfidenceFilter(0.5), 'station-01')
    assert engine.process(window()) == []
    assert model.calls == [(10, CANDIDATE_FLOOR, True)]
    # Above the floor but below the threshold: a candidate, rejected by the filter.
    assert engine.stats['candidates'] == 1 and engine.filter.stats['below_threshold'] == 1
    assert engine.stats['empty'] == 1 and engine.stats['errors'] == 0


def test_filter_sees_the_rounded_score_that_is_published():
    engine = Inference(Model((('Turdus merula', 0.49996),)), ConfidenceFilter(0.5), 'station-01')
    (event,) = engine.process(window())
    assert event['confidence'] == 0.5


def test_model_failure_is_not_reported_as_no_detection():
    engine = Inference(Model(fail=True), ConfidenceFilter(0.5), 'station-01')
    w = window()
    with pytest.raises(ValueError):
        engine.process(w)
    assert engine.stats['model_errors'] == 1 and engine.stats['errors'] == 1
    assert engine.stats['empty'] == 0 and engine.stats['processed'] == 0
    assert not any(w.pcm) and not engine._samples.any()


@pytest.mark.parametrize('stamp', ['not a time', '2026-11-17T10:00:00+01:00'])
def test_bad_window_metadata_is_an_input_error(stamp):
    engine = Inference(Model(), ConfidenceFilter(0.5), 'station-01')
    with pytest.raises(Exception):
        engine.process(window(stamp))
    assert engine.stats['input_errors'] == 1 and engine.stats['model_errors'] == 0


def test_latency_is_measured_per_window_against_the_budget():
    ticks = iter([0.0, 0.2, 10.0, 11.5, 20.0, 20.3])
    engine = Inference(Model(), ConfidenceFilter(0.5), 'station-01', clock=lambda: next(ticks))
    for _ in range(3):
        engine.process(window())
    latency = engine.latency()
    assert latency['windows'] == 3 and engine.stats['over_budget'] == 1
    assert latency['p50_s'] == pytest.approx(0.3) and latency['max_s'] == pytest.approx(1.5)
    assert latency['p95_s'] > 1.0 and latency['within_budget'] is False


def test_latency_without_windows_is_not_within_budget():
    assert Inference(Model(), ConfidenceFilter(), 'station-01').latency()['within_budget'] is False


@pytest.mark.parametrize('kwargs', [{'candidate_floor': 1.5}, {'max_candidates': 0}])
def test_inference_limits(kwargs):
    with pytest.raises(ValueError):
        Inference(Model(), ConfidenceFilter(), 'station-01', **kwargs)


@pytest.mark.parametrize('score,accepted', [(0.4999, False), (0.5, True), (0.5001, True),
                                            (float('nan'), False), (1.5, False)])
def test_confidence_filter_boundaries(score, accepted):
    f = ConfidenceFilter(0.5)
    assert f.accepts(Candidate(0, 'Turdus merula', 'Blackbird', score), None) is accepted
    assert f.revision == 'threshold-only'


# -- model files ------------------------------------------------------------------

def make_model_dir(root, precisions=('fp32', 'int8')):
    for precision in precisions:
        directory = root / 'birdnet-v2.4' / precision
        (directory / 'labels').mkdir(parents=True)
        name = 'audio-model.tflite' if precision == 'fp32' else f'audio-model-{precision}.tflite'
        (directory / name).write_bytes(b'model')
        (directory / 'labels' / 'en_us.txt').write_text('Turdus merula_Common Blackbird\nHuman vocal_Human vocal\n')
    return root


def test_find_model_in_the_fetch_script_layout(tmp_path):
    root = make_model_dir(tmp_path)
    for base in (root, root / 'birdnet-v2.4', root / 'birdnet-v2.4' / 'int8'):
        model, labels = find_model(base, 'int8')
        assert model.name == 'audio-model-int8.tflite' and labels.name == 'en_us.txt'
    with pytest.raises(FileNotFoundError, match='fp16'):
        find_model(root, 'fp16')
    with pytest.raises(ValueError):
        find_model(root, 'fp64')


class Interpreter:
    def __init__(self, outputs=2): self.outputs = outputs
    def allocate_tensors(self): pass
    def get_input_details(self): return [{'index': 0, 'shape': [1, WINDOW_SAMPLES], 'dtype': np.float32}]
    def get_output_details(self): return [{'index': 1, 'shape': [1, self.outputs], 'dtype': np.float32}]
    def set_tensor(self, index, value): pass
    def invoke(self): pass
    def get_tensor(self, index): return np.array([[3.0, 9.0]], dtype=np.float32)


def test_model_loaded_once_from_a_directory(tmp_path):
    model = BirdNet.from_dir(make_model_dir(tmp_path), 'fp32', interpreter=Interpreter())
    assert model.precision == 'fp32' and model.labels[1] == Label('Human vocal', 'Human vocal')
    assert model.version().startswith('GLOBAL_6K_V2.4-fp32+sha256.')
    # Human classes never become candidates, even with the highest score.
    assert [c.scientific_name for c in model.top(model.predict(np.zeros(10)), k=5)] == ['Turdus merula']


# -- corpus report ----------------------------------------------------------------

REC = [corpus.Recording(**{**r.__dict__}) for r in corpus.load_manifest()[:2]]


class CorpusModel(Model):
    """Scores the recording's species when the window is loud, nothing otherwise."""

    def __init__(self):
        super().__init__((('Turdus merula', 0.0), ('Erithacus rubecula', 0.0)))
        self.model_path, self.runtime_name, self.runtime_version = Path('audio-model.tflite'), 'fake', '0'
        self.num_threads, self.labels = 1, ['a', 'b']

    def predict(self, samples):
        level = float(np.abs(samples).max())
        return np.array([level, 1.0 - level], dtype=np.float32)


def decoded():
    t = np.arange(WINDOW_SAMPLES * 2) / 48000
    loud = (0.9 * np.sin(2 * np.pi * 3000 * t)).astype(np.float32)
    quiet = (0.05 * np.sin(2 * np.pi * 3000 * t)).astype(np.float32)
    return [(REC[0], loud), (REC[1], quiet)]


def test_to_pcm16_quantises_and_clips_like_arecord():
    out = bytearray(8)
    detect.to_pcm16(np.array([0.5, -1.0, 1.5, -2.0], dtype=np.float32), out)
    assert np.frombuffer(out, '<i2').tolist() == [16384, -32768, 32767, -32768]


def test_corpus_runs_are_reproducible_and_valid():
    runs = [detect.run_corpus(CorpusModel(), ConfidenceFilter(0.5), decoded()) for _ in range(2)]
    assert runs[0].digest == runs[1].digest and len(runs[0].events) == 4
    for event in runs[0].events:
        validate('detection', event)
    assert runs[0].recordings[0].expected_windows == 2
    assert runs[0].recordings[1].species == {'Erithacus rubecula': 2}
    text, ok = detect.report(runs, CorpusModel(), ConfidenceFilter(0.5), observed_at=detect.DEFAULT_OBSERVED_AT)
    assert ok and 'digests identical' in text and 'Scores are model scores' in text


def test_different_observation_times_change_the_events_but_not_their_content():
    a = detect.run_corpus(CorpusModel(), ConfidenceFilter(0.5), decoded())
    b = detect.run_corpus(CorpusModel(), ConfidenceFilter(0.5), decoded(), observed_at='2026-01-15T05:00:00.000Z')
    assert a.digest != b.digest
    assert [e['confidence'] for e in a.events] == [e['confidence'] for e in b.events]


def test_check_events_reports_bad_events():
    event = detect.run_corpus(CorpusModel(), ConfidenceFilter(0.5), decoded()).events[0]
    bad = {**event, 'confidence': 0.123456, 'model': {'name': 'BirdNET', 'version': 'other'}}
    problems = detect.check_events([bad], CorpusModel().version())
    assert len(problems) == 2


def test_detect_main_writes_report_and_events(tmp_path, capsys):
    events = tmp_path / 'events.jsonl'
    code = detect.main(['--runs', '2', '--events', str(events), '--cache', str(tmp_path)],
                       model_loader=lambda *a, **k: CorpusModel(),
                       decoder=lambda path: dict(decoded())[next(r for r in REC if r.file == path.name)],
                       fetcher=lambda recs, cache: [cache / r.file for r in REC])
    out = capsys.readouterr().out
    assert code == 0, out
    assert '# Issue #16' in out and '| Authorised corpus produces reproducible normalized events | PASS' in out
    lines = events.read_text().splitlines()
    assert len(lines) == 4 and all(json.loads(line)['station_id'] == 'corpus-station' for line in lines)


def test_detect_main_fails_on_model_errors(tmp_path, capsys):
    broken = CorpusModel()
    broken.fail = True
    broken.predict = Model.predict.__get__(broken)
    code = detect.main(['--cache', str(tmp_path)], model_loader=lambda *a, **k: broken,
                       decoder=lambda path: decoded()[0][1],
                       fetcher=lambda recs, cache: [cache / r.file for r in REC])
    assert code == 1
    capsys.readouterr()


# -- soak with the model ------------------------------------------------------------

def test_soak_with_inference_consumer_reports_latency(tmp_path, capsys):
    from test_bounded_windows import paced_factory

    code = soak.main(['--seconds', '0.5', '--warmup', '0', '--scan', str(tmp_path), '--model-dir', 'x'],
                     stream_factory=paced_factory(0.02), device_resolver=lambda: 'fake',
                     consumer_factory=lambda args: soak.InferenceConsumer(
                         Inference(Model(), ConfidenceFilter(0.5), 'soak-run')))
    out = capsys.readouterr().out
    assert code == 0, out
    assert '## Inference' in out and 'Turdus merula' in out and 'p95' in out


# -- service ------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def restore_logging():
    """``service.main`` installs a JSON handler on the root logger; undo it."""
    import logging
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def scripted_worker(script, pace_s=0.01):
    def factory(device, pool, queue):
        stop_holder = {}

        def stream_factory(config):
            stream = FakeStream(config, script, [])
            stream.stop = stop_holder.setdefault('stop', threading.Event())
            read = stream.read_window

            def paced(buffer):  # a real device delivers a window every 3 s, not instantly
                threading.Event().wait(pace_s)
                return read(buffer)

            stream.read_window = paced
            return stream

        return CaptureWorker(lambda: 'fake', pool, queue, stream_factory=stream_factory,
                             backoff_s=(0.0,), wall_clock=lambda: 1_794_909_603.0)
    return factory


def test_service_dry_run_prints_valid_events_and_stops(capsys):
    code = service.main(['--dry-run', '--minutes', '0.01', '--metrics-interval', '0.2'],
                        model_loader=lambda *a, **k: Model(),
                        worker_factory=scripted_worker(['ok'] + ['ok'] * 5))
    out = capsys.readouterr()
    assert code == 0
    events = [json.loads(line) for line in out.out.splitlines()]
    assert events and all(validate('detection', e) is None for e in events)
    metrics = [json.loads(line) for line in out.err.splitlines() if '"audio metrics"' in line]
    assert metrics and metrics[-1]['final'] is True
    final = metrics[-1]['metrics']
    assert final['pool']['free'] == final['pool']['size'] == 4
    assert final['inference']['processed'] >= 1 and final['publisher']['published'] == len(events)
    assert 'pcm' not in out.err


def test_service_exits_for_restart_after_consecutive_model_failures(capsys):
    code = service.main(['--dry-run', '--minutes', '1', '--max-consecutive-errors', '3'],
                        model_loader=lambda *a, **k: Model(fail=True),
                        worker_factory=scripted_worker(['ok'] * 50))
    assert code == 1
    err = capsys.readouterr().err
    assert 'too many consecutive failures' in err


def test_run_service_keeps_going_after_an_isolated_failure():
    queue = WindowQueue(2)
    pool = WindowPool.for_queue(queue)
    model = Model()
    original = model.predict
    calls = []

    def flaky(samples):
        calls.append(1)
        if len(calls) == 1:
            raise ValueError('model returned non-finite scores')
        return original(samples)

    model.predict = flaky
    out = io.StringIO()
    publisher = service.StdoutPublisher(out)
    pipeline = PublishingPipeline(queue, Inference(model, ConfidenceFilter(0.5), 'station-01'), publisher)
    worker = scripted_worker(['ok'] * 20)('fake', pool, queue)
    beats = []
    code = service.run_service(pipeline, worker, pool, threading.Event(), seconds=0.5,
                               heartbeat=lambda: beats.append(1))
    assert code == 0 and beats
    assert pipeline.inference.stats['model_errors'] == 1 and publisher.stats['published'] >= 1


def test_service_exits_when_the_capture_thread_dies():
    queue = WindowQueue(2)
    pool = WindowPool.for_queue(queue)
    worker = scripted_worker([])('fake', pool, queue)

    def broken_run(stop):
        return  # as if an unexpected exception had ended the thread

    worker.run = broken_run
    pipeline = PublishingPipeline(queue, Inference(Model(), ConfidenceFilter(0.5), 'station-01'),
                                  service.StdoutPublisher(io.StringIO()))
    beats = []
    code = service.run_service(pipeline, worker, pool, threading.Event(), seconds=5,
                               heartbeat=lambda: beats.append(1))
    assert code == 1 and len(beats) <= 1


def test_service_rejects_bad_arguments(capsys):
    assert service.main(['--threads', '0']) == 2


def test_snapshot_is_json_and_has_no_audio():
    queue = WindowQueue(2)
    pool = WindowPool.for_queue(queue)
    worker = scripted_worker([])('fake', pool, queue)
    inference = Inference(Model(), ConfidenceFilter(0.5), 'station-01')
    data = service.snapshot(worker, queue, pool, inference, service.StdoutPublisher(io.StringIO()), {})
    text = json.dumps(data)
    assert data['latency']['p95_s'] is None and data['filter']['revision'] == 'threshold-only'
    assert data['queue']['capacity'] == 2 and 'pcm' not in text


# -- systemd unit (ADR 0006) ----------------------------------------------------------

UNIT = Path(__file__).resolve().parents[2] / 'deploy' / 'systemd' / 'txori-inference.service'


def unit_settings():
    settings = {}
    for line in UNIT.read_text().splitlines():
        if '=' in line and not line.startswith('#'):
            key, _, value = line.partition('=')
            settings.setdefault(key, []).append(value)
    return settings


def test_inference_unit_keeps_audio_off_disk_and_network():
    s = unit_settings()
    for key, value in {'LimitCORE': '0', 'ProtectSystem': 'strict', 'PrivateTmp': 'yes',
                       'MemorySwapMax': '0', 'IPAddressDeny': 'any', 'IPAddressAllow': 'localhost',
                       'DevicePolicy': 'closed', 'DeviceAllow': 'char-alsa rw', 'NoNewPrivileges': 'yes',
                       'SupplementaryGroups': 'audio', 'Type': 'notify'}.items():
        assert s[key] == [value], key
    assert 'ReadWritePaths' not in s and 'StateDirectory' not in s and 'LogsDirectory' not in s
    assert s['ExecStart'] == ['/opt/txori-kantua/venv/bin/python -m txori_kantua.audio.service']
    assert int(s['WatchdogSec'][0]) >= 30


# -- real model (TXORI_BIRDNET_MODEL_DIR) ----------------------------------------------

MODEL_DIR = os.environ.get('TXORI_BIRDNET_MODEL_DIR')


@pytest.mark.model
@pytest.mark.skipif(not MODEL_DIR, reason='TXORI_BIRDNET_MODEL_DIR not set')
def test_real_model_corpus_events_are_reproducible():
    recording = next(r for r in corpus.load_manifest() if r.species == 'Parus major')
    path = recording.path(corpus.DEFAULT_CACHE)
    if not path.exists():
        pytest.skip('corpus not cached: python -m txori_kantua.audio.benchmark fetch')
    model = BirdNet.from_dir(MODEL_DIR, 'fp32', num_threads=1)
    samples = corpus.decode(path)
    runs = [detect.run_corpus(model, ConfidenceFilter(0.5), [(recording, samples)]) for _ in range(2)]
    assert runs[0].digest == runs[1].digest
    assert runs[0].recordings[0].expected_windows >= 10
    assert runs[0].stats.get('errors', 0) == 0 and runs[0].latency['within_budget']
    assert load_labels(find_model(MODEL_DIR, 'fp32')[1])[0].scientific_name
