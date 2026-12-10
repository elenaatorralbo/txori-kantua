"""Recognition quality evaluation (#25).

Metrics are checked on hand-built windows with known answers; the command is
run with a fake model. The test marked ``model`` runs the real report when
the corpus is cached.
"""

import json
import math
import os
from pathlib import Path

import numpy as np
import pytest

from txori_kantua.audio import corpus, quality
from txori_kantua.audio.birdnet import WINDOW_SAMPLES, Candidate
from txori_kantua.audio.filtering import DEFAULT_CONFIG, ConfidenceFilter
from txori_kantua.audio.quality import NONE, Criterion, Synthetic, WindowResult, evaluate

TUR, ERI, LOR = 'Turdus merula', 'Erithacus rubecula', 'Trichoglossus moluccanus'


class Source:
    def __init__(self, id, label, page_url=''):
        self.id, self.label, self.page_url = id, label, page_url
        self.truth = label or NONE


def event(name, score):
    return {'species': {'scientific_name': name}, 'confidence': score}


def windows():
    blackbird, robin, rain = Source('XC1', TUR), Source('XC2', ERI), Source('NEG', None)
    return [
        WindowResult(blackbird, 0, [event(TUR, 0.9)]),               # TP
        WindowResult(blackbird, 1, [event(TUR, 0.4), event(LOR, 0.8)]),  # TP below 0.5; FP lorikeet
        WindowResult(blackbird, 2, []),                               # FN (bird silent?)
        WindowResult(robin, 0, [event(ERI, 0.6), event(TUR, 0.55)]),  # TP + FP (maybe background)
        WindowResult(robin, 1, []),                                   # FN
        WindowResult(rain, 0, []),                                    # correct negative
        WindowResult(rain, 1, [event(ERI, 0.3)]),                     # false alarm below 0.5
    ]


def test_metrics_and_denominators_at_a_threshold():
    m = evaluate(windows(), 0.5)
    assert (m.bird_windows, m.negative_windows, m.recordings) == (5, 2, 2)
    assert (m.true_positives, m.events, m.false_positives) == (2, 4, 2)
    assert m.precision == 0.5 and m.recall == 0.4 and m.false_alarm_rate == 0.0
    assert m.recordings_found == 2 and m.recording_recall == 1.0
    assert m.per_species[TUR] == {'windows': 3, 'tp': 1, 'predicted': 2, 'fp': 1}
    assert m.per_species[LOR] == {'predicted': 1, 'fp': 1}


def test_lower_threshold_finds_more_and_raises_false_alarms():
    m = evaluate(windows(), 0.3)
    assert m.true_positives == 3 and m.events == 6 and m.false_alarm_windows == 1
    assert m.false_alarm_rate == 0.5


def test_listening_review_turns_confirmed_background_birds_into_correct_detections():
    reviews = {('XC2', 0, TUR): 'background', ('XC1', 3, LOR): 'false'}
    m = evaluate(windows(), 0.5, reviews)
    assert m.reviewed_background == 1 and m.precision == 0.5 and m.precision_reviewed == 0.75


def test_criterion_parts_are_evaluated_separately():
    m = evaluate(windows(), 0.5)
    assert m.meets(Criterion(0.02, 0.8, 0.8)) == {'false_alarm_rate': True, 'precision': False,
                                                  'recording_recall': True}
    assert all(m.meets(Criterion(0.5, 0.5, 1.0)).values())


def test_recommend_returns_the_lowest_threshold_meeting_the_criterion():
    assert quality.recommend(windows(), (0.3, 0.5, 0.7), {}, Criterion(0.1, 0.5, 0.5)) == 0.5
    assert quality.recommend(windows(), (0.3, 0.5), {}, Criterion(0.0, 1.0, 1.0)) is None


def test_confusion_matrix_uses_top1_and_keeps_unlabelled_species_apart():
    rows, columns, counts = quality.confusion(windows(), 0.5)
    assert rows == [ERI, TUR, NONE] and columns == [ERI, TUR, 'other', NONE]
    assert counts[(TUR, TUR)] == 1 and counts[(TUR, 'other')] == 1 and counts[(TUR, NONE)] == 1
    assert counts[(ERI, ERI)] == 1 and counts[(NONE, NONE)] == 2
    assert sum(counts.values()) == 7


def test_disagreements_list_every_detection_off_the_label():
    wrong = quality.disagreements(windows(), 0.5)
    assert [(w.source.id, w.offset_s, n) for w, n, _ in wrong] == [('XC1', 3.0, LOR), ('XC2', 0.0, TUR)]


def test_metrics_without_data_are_not_a_number():
    m = evaluate([], 0.5)
    assert math.isnan(m.precision) and math.isnan(m.recall) and math.isnan(m.false_alarm_rate)


@pytest.mark.parametrize('generator', ['silence', 'white-noise', 'pink-noise', 'brown-noise', 'mains-hum', 'tone-1khz'])
def test_generated_negatives_are_deterministic_windows(generator):
    item = Synthetic(f'SYN-{generator}', generator, 2, seed=7)
    a, b = quality.synthetic_windows(item), quality.synthetic_windows(item)
    assert len(a) == 2 and all(w.shape == (WINDOW_SAMPLES,) and w.dtype == np.float32 for w in a)
    assert all(np.array_equal(x, y) for x, y in zip(a, b))
    assert float(np.abs(np.concatenate(a)).max()) <= 1.0
    if generator == 'silence':
        assert not np.concatenate(a).any()


def test_unknown_generator_is_rejected():
    with pytest.raises(ValueError):
        quality.synthetic_windows(Synthetic('x', 'birdsong', 1))


def test_review_file(tmp_path):
    path = tmp_path / 'review.csv'
    path.write_text('recording,offset_s,species,verdict\nXC2,0,Turdus merula,background\nXC1,3.0,Trichoglossus moluccanus,False\n')
    assert quality.load_reviews(path) == {('XC2', 0, TUR): 'background', ('XC1', 3, LOR): 'false'}
    path.write_text('recording,offset_s,species,verdict\nXC2,0,Turdus merula,maybe\n')
    with pytest.raises(ValueError):
        quality.load_reviews(path)


# -- the committed corpus manifest ---------------------------------------------------

def test_committed_manifest_is_labelled_licensed_and_has_negatives():
    recordings, synthetic, data = quality.load_manifest()
    allowed = json.loads(DEFAULT_CONFIG.read_text())['seasons']['bizkaia']['5']
    birds = [r for r in recordings if r.kind == 'bird']
    negatives = [r for r in recordings if r.kind == 'negative']
    assert len(birds) >= 15 and len({r.label for r in birds}) >= 15 and len(negatives) >= 4 and synthetic
    for r in recordings:
        assert len(r.sha256) == 64 and r.bytes > 0 and r.author and r.license_url, r.id
        assert 'NC' not in r.license and 'ND' not in r.license, r.id
        assert r.download_url.startswith('https://upload.wikimedia.org/'), r.id
        assert 'voice' not in r.notes.lower() or 'no birds or voices' in r.notes.lower(), r.id
    for r in birds:
        assert r.label in allowed, f'{r.label} would be removed by the filter, not by the model'
    assert 'weak label' in data['label_policy']


def test_benchmark_corpus_is_part_of_the_quality_corpus():
    quality_ids = {r.id: r for r in quality.load_manifest()[0]}
    for rec in corpus.load_manifest():
        assert quality_ids[rec.id].sha256 == rec.sha256 and quality_ids[rec.id].label == rec.species


def test_manifest_rejects_inconsistent_labels(tmp_path):
    data = json.loads(quality.MANIFEST.read_text())
    data['recordings'][0]['label'] = None
    path = tmp_path / 'm.json'
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        quality.load_manifest(path)


# -- the command with a fake model ----------------------------------------------------

class FakeModel:
    """Recognises the blackbird when the window is loud; sees a lorikeet in noise."""

    labels = ['a', 'b']

    def version(self):
        return 'GLOBAL_6K_V2.4-fp32+sha256.000000000000'

    def predict(self, samples):
        level = float(np.abs(samples).max())
        return np.array([level, 0.6 if 0.02 < level < 0.5 else 0.0], dtype=np.float32)

    def top(self, scores, *, k, min_confidence, species_only):
        found = [Candidate(0, TUR, TUR, float(scores[0])), Candidate(1, LOR, LOR, float(scores[1]))]
        return [c for c in sorted(found, key=lambda c: -c.confidence) if c.confidence >= min_confidence][:k]


def small_manifest(tmp_path):
    data = json.loads(quality.MANIFEST.read_text())
    bird = next(r for r in data['recordings'] if r['label'] == TUR)
    negative = next(r for r in data['recordings'] if r['kind'] == 'negative')
    data['recordings'] = [bird, negative]
    data['synthetic'] = [{'id': 'SYN-silence', 'generator': 'silence', 'windows': 2}]
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(data))
    return path, bird, negative


def decoded(bird, negative):
    t = np.arange(WINDOW_SAMPLES * 3) / 48000
    loud = (0.9 * np.sin(2 * np.pi * 3000 * t)).astype(np.float32)
    rain = (0.1 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
    return {bird['file']: loud, negative['file']: rain}


def test_report_end_to_end_with_a_fake_model(tmp_path, capsys):
    path, bird, negative = small_manifest(tmp_path)
    audio = decoded(bird, negative)
    code = quality.main(['--cache', str(tmp_path), '--thresholds', '0.3', '0.5', '0.7'],
                        model_loader=lambda *a, **k: FakeModel(), decoder=lambda p: audio[p.name],
                        fetcher=lambda recs, cache: [cache / r.file for r in recs], manifest=path)
    out = capsys.readouterr().out
    assert code == 0, out
    for section in ('## Quality criterion (ADR 0008)', '## Confusion matrix', '## Threshold sweep',
                    '## Per species at the station setting', '## Detections that disagree with the labels (0)'):
        assert section in out
    assert '| False alarms on negative windows | ≤ 2.0 % | 0.0 % (0/5) | PASS |' in out
    assert 'filter `bizkaia-' in out
    # Without the seasonal filter the lorikeet appears in the rain: the sweep shows it.
    assert '| 0.50 | 100.0 % (3/3) |' in out and '| 50.0 % (3/6) |' in out


def test_report_fails_when_the_criterion_is_not_met(tmp_path, capsys):
    path, bird, negative = small_manifest(tmp_path)
    audio = decoded(bird, negative)
    code = quality.main(['--cache', str(tmp_path), '--threshold-only', '--thresholds', '0.5'],
                        model_loader=lambda *a, **k: FakeModel(), decoder=lambda p: audio[p.name],
                        fetcher=lambda recs, cache: [cache / r.file for r in recs], manifest=path)
    out = capsys.readouterr().out
    assert code == 1
    assert 'filter `threshold-only`' in out and '*Trichoglossus moluccanus*' in out


# -- real model ---------------------------------------------------------------------------

MODEL_DIR = os.environ.get('TXORI_BIRDNET_MODEL_DIR')


@pytest.mark.model
@pytest.mark.skipif(not MODEL_DIR, reason='TXORI_BIRDNET_MODEL_DIR not set')
def test_real_model_report_meets_the_criterion(capsys):
    recordings, _, _ = quality.load_manifest()
    if not all(r.path(corpus.DEFAULT_CACHE).exists() for r in recordings):
        pytest.skip('quality corpus not cached: python -m txori_kantua.audio.quality fetches it')
    code = quality.main(['--model-dir', MODEL_DIR, '--precision', 'fp32'])
    out = capsys.readouterr().out
    assert code == 0, out
