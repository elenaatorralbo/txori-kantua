"""Seasonal, geographic and confidence filtering (#17).

Deterministic tests with the packaged configuration and a fake location
model. Tests marked ``model`` use BirdNET's real meta-model
(TXORI_BIRDNET_MODEL_DIR).
"""

import argparse
import copy
import json
import os
from datetime import date

import numpy as np
import pytest
from test_bounded_windows import filled
from test_inference import Model

from txori_kantua.audio import detect, species_list
from txori_kantua.audio.birdnet import Candidate, Label, file_sha256, find_model, load_labels
from txori_kantua.audio.filtering import (DEFAULT_CONFIG, ConfidenceFilter, DetectionFilter,
                                          add_filter_arguments, filter_from_args, load_filter_config)
from txori_kantua.audio.pipeline import Inference, WindowPool

JUNE, JANUARY = date(2026, 6, 15), date(2026, 1, 15)


def candidate(name, score):
    return Candidate(0, name, name, score)


def config_data():
    return json.loads(DEFAULT_CONFIG.read_text(encoding='utf-8'))


def write(tmp_path, data):
    path = tmp_path / 'filter.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


# -- thresholds --------------------------------------------------------------------

def make(**kwargs):
    params = dict(threshold=.5, region='r', revision='test',
                  seasons={'r': {str(m): ['Turdus merula', 'Hirundo rustica'] for m in range(1, 13)}})
    params.update(kwargs)
    return DetectionFilter(**params)


@pytest.mark.parametrize('score,accepted', [(0.4999, False), (0.5, True), (0.5001, True), (1.0, True)])
def test_global_threshold_edges_are_deterministic(score, accepted):
    f = make()
    assert all(f.accepts(candidate('Turdus merula', score), JUNE) is accepted for _ in range(3))


@pytest.mark.parametrize('score,accepted', [(0.7999, False), (0.8, True)])
def test_species_threshold_overrides_the_global_one(score, accepted):
    f = make(species_thresholds={'Hirundo rustica': 0.8})
    assert f.accepts(candidate('Hirundo rustica', score), JUNE) is accepted
    assert f.accepts(candidate('Turdus merula', 0.6), JUNE)
    if not accepted:
        assert f.stats['below_species_threshold'] == 1 and f.stats['below_threshold'] == 0


def test_rejections_are_counted_by_reason_without_audio():
    f = make(seasons={'r': {'6': ['Turdus merula']}})
    decisions = [
        f.accepts(candidate('Turdus merula', 0.9), JUNE),
        f.accepts(candidate('Turdus merula', 0.2), JUNE),
        f.accepts(candidate('Apus apus', 0.9), JUNE),
        f.accepts(candidate('Turdus merula', 0.9), JANUARY),
        f.accepts(candidate('Turdus merula', float('nan')), JUNE),
    ]
    assert decisions == [True, False, False, False, False]
    assert dict(f.stats) == {'accepted': 1, 'below_threshold': 1, 'outside_allowlist': 1,
                             'missing_context': 1, 'invalid_score': 1}


@pytest.mark.parametrize('kwargs', [{'threshold': 1.5}, {'threshold': True}, {'candidate_floor': -1},
                                    {'threshold': 0.05}, {'species_thresholds': {'Turdus merula': 0.05}},
                                    {'species_thresholds': {'Turdus merula': float('nan')}}])
def test_invalid_thresholds_are_rejected(kwargs):
    with pytest.raises(ValueError):
        make(**kwargs)


# -- configuration file ----------------------------------------------------------------

def test_packaged_configuration_loads_with_twelve_months_and_rationale():
    f = load_filter_config()
    data = config_data()
    assert f.revision == data['revision'] and f.region == 'bizkaia' and f.threshold == 0.6
    assert f.candidate_floor == 0.1 and f.species_thresholds == {}
    assert 'corpus' in data['threshold_rationale'] and '#25' in data['threshold_rationale']
    assert sorted(data['seasons']['bizkaia'], key=int) == [str(m) for m in range(1, 13)]
    assert data['source']['meta_model_sha256'] and data['source']['occurrence_threshold'] == 0.03


def test_packaged_configuration_stores_only_a_coarse_cell():
    data = config_data()
    location = data['location']
    assert location['grid_degrees'] >= 0.5
    lat, lon = location['cell_centre']
    assert lat % 0.5 == 0 and lon % 0.5 == 0
    numbers = set()

    def walk(value):
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            numbers.add(value)

    walk(data)
    # Version, thresholds, grid, weeks per month and the cell: no finer position anywhere.
    assert numbers <= {1, 4, 0.5, 0.6, 0.1, 0.03, lat, lon}


def test_corpus_species_are_allowed_all_year_in_bizkaia():
    f = load_filter_config()
    for name in ('Turdus merula', 'Erithacus rubecula', 'Parus major', 'Fringilla coelebs',
                 'Troglodytes troglodytes'):
        for month in range(1, 13):
            assert f.accepts(candidate(name, 0.9), date(2026, month, 10)), (name, month)


def test_changing_the_date_changes_the_decision_for_a_migrant():
    """Controlled case: the barn swallow and the swift are summer visitors."""
    f = load_filter_config()
    for name in ('Hirundo rustica', 'Apus apus'):
        assert f.accepts(candidate(name, 0.9), JUNE)
        assert not f.accepts(candidate(name, 0.9), JANUARY)
    assert f.stats['outside_allowlist'] == 2


def test_species_from_another_continent_are_never_accepted():
    """The false positive of #8: an Australian lorikeet for a blackbird recording."""
    f = load_filter_config()
    assert not any(f.accepts(candidate('Trichoglossus moluccanus', 0.99), date(2026, m, 1)) for m in range(1, 13))


def test_threshold_override_is_recorded_in_the_revision():
    f = load_filter_config(threshold=0.7)
    assert f.threshold == 0.7 and f.revision.endswith('+threshold=0.7')


@pytest.mark.parametrize('change,message', [
    (lambda d: d.pop('threshold_rationale'), 'threshold_rationale'),
    (lambda d: d.update(threshold_rationale=' '), 'rationale'),
    (lambda d: d['seasons']['bizkaia'].pop('7'), 'twelve months'),
    (lambda d: d.update(version=2), 'version'),
    (lambda d: d['seasons']['bizkaia'].update({'5': ['Blackbird']}), 'scientific names'),
    (lambda d: d.update(species_thresholds={'Turdus merula': {'threshold': 0.8}}), 'rationale'),
    (lambda d: d.update(species_thresholds={'Turdus merula': {'threshold': 2, 'rationale': 'x'}}), r'\[0,1\]'),
])
def test_incomplete_configuration_is_rejected(tmp_path, change, message):
    data = copy.deepcopy(config_data())
    change(data)
    with pytest.raises(ValueError, match=message):
        load_filter_config(write(tmp_path, data))


def test_species_threshold_with_rationale_is_applied(tmp_path):
    data = config_data()
    data['species_thresholds'] = {'Turdus merula': {'threshold': 0.8, 'rationale': 'common, many look-alikes'}}
    f = load_filter_config(write(tmp_path, data))
    assert not f.accepts(candidate('Turdus merula', 0.7), JUNE)
    assert f.accepts(candidate('Parus major', 0.7), JUNE)


def test_command_line_filter_choice(tmp_path):
    parser = argparse.ArgumentParser()
    add_filter_arguments(parser)
    assert isinstance(filter_from_args(parser.parse_args([])), DetectionFilter)
    only = filter_from_args(parser.parse_args(['--threshold-only', '--threshold', '0.7']))
    assert isinstance(only, ConfidenceFilter) and only.threshold == 0.7
    custom = filter_from_args(parser.parse_args(['--filter', str(write(tmp_path, config_data())),
                                                 '--threshold', '0.6']))
    assert custom.threshold == 0.6


# -- inference with the filter ---------------------------------------------------------

def test_inference_publishes_only_species_in_season_here():
    model = Model((('Turdus merula', 0.9), ('Trichoglossus moluccanus', 0.95), ('Hirundo rustica', 0.8)))
    engine = Inference(model, load_filter_config(), 'station-01')
    june = engine.process(filled(WindowPool(1), '2026-06-15T05:00:00Z'))
    january = engine.process(filled(WindowPool(1), '2026-01-15T05:00:00Z'))
    assert sorted(e['species']['scientific_name'] for e in june) == ['Hirundo rustica', 'Turdus merula']
    assert [e['species']['scientific_name'] for e in january] == ['Turdus merula']
    assert engine.filter.stats['outside_allowlist'] == 3 and engine.filter.stats['accepted'] == 3
    assert model.calls[0][1] == 0.1  # inference uses the configuration's candidate floor
    assert all('lat' not in json.dumps(e) and 'location' not in e for e in june + january)


# -- generator ------------------------------------------------------------------------

LABELS = [Label('Turdus merula', 'Eurasian Blackbird'), Label('Hirundo rustica', 'Barn Swallow'),
          Label('Trichoglossus moluccanus', 'Rainbow Lorikeet'), Label('Human vocal', 'Human vocal')]


class MetaInterpreter:
    """Fake meta-model: blackbird in Europe, swallow in European summer, lorikeet in Australia."""

    def __init__(self): self.inputs = []
    def allocate_tensors(self): pass
    def get_input_details(self): return [{'index': 0, 'shape': [1, 3]}]
    def get_output_details(self): return [{'index': 1, 'shape': [1, len(LABELS)]}]
    def set_tensor(self, index, value): self.inputs.append(value.tolist()[0]); self._x = value[0]
    def invoke(self): pass

    def get_tensor(self, index):
        lat, lon, week = self._x
        europe = lat > 30
        return np.array([[0.9 if europe else 0.0, 0.8 if europe and 13 <= week <= 36 else 0.01,
                          0.0 if europe else 0.9, 0.99]], dtype=np.float32)


def meta():
    return species_list.MetaModel('meta-model.tflite', interpreter=MetaInterpreter())


def test_snap_and_weeks():
    assert species_list.snap(43.26, 0.5) == 43.5 and species_list.snap(-2.93, 0.5) == -3.0
    assert list(species_list.weeks_of(1)) == [1, 2, 3, 4] and list(species_list.weeks_of(12)) == [45, 46, 47, 48]


def test_location_changes_the_allowlist_in_a_controlled_case():
    here = species_list.monthly_allowlists(meta(), LABELS, 43.5, -3.0)
    australia = species_list.monthly_allowlists(meta(), LABELS, -34.0, 151.0)
    assert here['6'] == ['Hirundo rustica', 'Turdus merula'] and here['1'] == ['Turdus merula']
    assert australia['6'] == ['Trichoglossus moluccanus']
    assert all('Human vocal' not in names for names in here.values())  # never a species


def test_generated_config_never_contains_the_exact_position():
    m = meta()
    config = species_list.build_config(m, LABELS, region='test', lat=43.2634, lon=-2.9349,
                                       today=date(2026, 11, 30))
    text = json.dumps(config)
    assert '43.2634' not in text and '-2.9349' not in text
    assert config['location']['cell_centre'] == [43.5, -3.0]
    assert all(row[:2] == [43.5, -3.0] for row in m._interpreter.inputs)  # only the cell is ever used
    assert DetectionFilter(threshold=config['threshold'], region='test', seasons=config['seasons'],
                           revision=config['revision'])


@pytest.mark.parametrize('kwargs', [{'region': 'Bizkaia'}, {'region': ''}, {'grid': 0}, {'threshold': 0.01}])
def test_generator_rejects_bad_settings(kwargs):
    params = dict(region='test', lat=43.2, lon=-2.9)
    params.update(kwargs)
    with pytest.raises(ValueError):
        species_list.build_config(meta(), LABELS, **params)


# -- corpus report with the filter --------------------------------------------------------

def test_detect_report_shows_filter_decisions_and_sweep(tmp_path, capsys):
    from test_inference import REC, CorpusModel, decoded

    code = detect.main(['--runs', '2', '--sweep', '0.3', '0.5', '--cache', str(tmp_path)],
                       model_loader=lambda *a, **k: CorpusModel(),
                       decoder=lambda path: dict(decoded())[next(r for r in REC if r.file == path.name)],
                       fetcher=lambda recs, cache: [cache / r.file for r in REC])
    out = capsys.readouterr().out
    assert code == 0, out
    assert '`bizkaia-' in out and 'Filter decisions on candidates' in out
    assert '## Threshold sweep' in out and '| 0.30 |' in out and '| 0.50 |' in out


# -- real meta-model --------------------------------------------------------------------

MODEL_DIR = os.environ.get('TXORI_BIRDNET_MODEL_DIR')


@pytest.mark.model
@pytest.mark.skipif(not MODEL_DIR, reason='TXORI_BIRDNET_MODEL_DIR not set')
def test_real_meta_model_responds_to_date_and_location():
    model_path, labels_path = find_model(MODEL_DIR, 'fp32')
    real = species_list.MetaModel(model_path.with_name('meta-model.tflite'))
    labels = load_labels(labels_path)
    here = species_list.monthly_allowlists(real, labels, 43.5, -3.0)
    sydney = species_list.monthly_allowlists(real, labels, -34.0, 151.0)
    assert 'Hirundo rustica' in here['6'] and 'Hirundo rustica' not in here['1']
    assert 'Trichoglossus moluccanus' not in here['6'] and 'Trichoglossus moluccanus' in sydney['6']
    assert 'Turdus merula' in here['1'] and 'Turdus merula' in here['6']


@pytest.mark.model
@pytest.mark.skipif(not MODEL_DIR, reason='TXORI_BIRDNET_MODEL_DIR not set')
def test_packaged_configuration_matches_the_installed_meta_model():
    model_path, labels_path = find_model(MODEL_DIR, 'fp32')
    meta_path = model_path.with_name('meta-model.tflite')
    data = config_data()
    lat, lon = data['location']['cell_centre']
    regenerated = species_list.monthly_allowlists(species_list.MetaModel(meta_path), load_labels(labels_path),
                                                  lat, lon)
    assert regenerated == data['seasons']['bizkaia']
    assert file_sha256(meta_path) == data['source']['meta_model_sha256']
