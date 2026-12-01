"""Dashboard definition against the real schema; not a test of Grafana itself (#21).

Rendering and the SQLite data source are checked with a live Grafana by
``tools/check_dashboard.py`` (docs/dashboard.md).
"""
import importlib.util
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from txori_kantua.messaging.events import availability, new_detection, new_environment, new_health, reading
from txori_kantua.messaging.timestamps import parse_timestamp
from txori_kantua.storage import Store

ROOT = Path(__file__).parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = load('build_dashboard')
DASHBOARDS = {path.name: json.loads(path.read_text()) for path in sorted((ROOT / 'dashboards').glob('txori*.json'))}
OVERVIEW = DASHBOARDS['txori.json']
#: Every panel that queries data, in every dashboard (the overview repeats some).
PANELS = [panel for d in DASHBOARDS.values() for panel in d['panels'] if panel['type'] not in ('row', 'text')]
#: Panels of the section dashboards: each one exactly once.
SECTION_PANELS = [panel for name, d in DASHBOARDS.items() if name != 'txori.json'
                  for panel in d['panels'] if panel['type'] not in ('row', 'text')]
FROM, TO = '1794000000000', '1799999999999'  # from 6 November 2026 on


def run(db, name, start=FROM, end=TO):
    query = builder.SQL[name].replace('$__from', start).replace('$__to', end)
    return [dict(row) for row in db.execute(query)]


def detection(at, species='Turdus merula', confidence=.8):
    return new_detection(station_id='station-01', scientific_name=species, confidence=confidence,
                         observed_at=at, window_end=parse_timestamp(at) + timedelta(seconds=3), model_name='BirdNET', model_version='synthetic-test')


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / 'events.sqlite')
    yield store
    store.close()


def test_committed_dashboard_and_query_reference_are_generated():
    assert builder.main(['--check']) == 0
    assert (ROOT / 'dashboards' / 'queries.sql').read_text() == builder.queries_sql()


def test_every_panel_query_runs_on_an_empty_database_without_rows_or_errors(store):
    assert len(SECTION_PANELS) == 19
    assert len({p['title'] for p in SECTION_PANELS}) == 19
    for panel in PANELS:
        query = panel['targets'][0]['rawQueryText'].replace('$__from', FROM).replace('$__to', TO)
        rows = store.db.execute(query).fetchall()
        # No data must stay "no rows" (or a count of 0), never invented values.
        assert rows == [] or [tuple(r) for r in rows] == [(0,)], panel['title']


def test_every_channel_shows_its_unit_and_a_no_data_text():
    units = {p['title']: p['fieldConfig']['defaults'].get('unit') for p in PANELS if p['type'] != 'table'}
    assert units['Temperature'] == 'celsius' and units['Relative humidity'] == 'percent'
    assert units['Pressure'] == 'pressurehpa' and units['Light (raw)'] == 'suffix: raw'
    assert units['SoC temperature'] == 'celsius' and units['Memory used'] == units['Disk free'] == 'bytes'
    assert all(units.values())
    for panel in PANELS:
        assert panel['fieldConfig']['defaults']['noValue'] == 'No data', panel['title']
        assert panel['description'], panel['title']
        if panel['type'] == 'timeseries':
            assert panel['fieldConfig']['defaults']['custom']['spanNulls'] is False, panel['title']
    # The tables that list channels carry the unit as a column of the stored data.
    assert ' unit,' in builder.SQL['latest_readings']
    assert 'not lux' in next(p for p in PANELS if p['title'] == 'Light (raw)')['description'].replace('NOT', 'not')


def test_dashboard_uses_the_provisioned_read_only_datasource():
    source = yaml.safe_load((ROOT / 'deploy/grafana/provisioning/datasources/txori.yml').read_text())['datasources'][0]
    assert source['jsonData']['pathOptions'] == 'mode=ro' and source['editable'] is False
    for panel in PANELS:
        assert panel['datasource'] == {'type': source['type'], 'uid': source['uid']}
        assert panel['targets'][0]['datasource']['uid'] == source['uid']
    provider = yaml.safe_load((ROOT / 'deploy/grafana/provisioning/dashboards/txori.yml').read_text())['providers'][0]
    compose = yaml.safe_load((ROOT / 'deploy/grafana/docker-compose.yml').read_text())['services']['grafana']
    assert any(v.endswith(f":{provider['options']['path']}:ro") for v in compose['volumes'])
    assert all(v.endswith(':ro') for v in compose['volumes'])
    assert compose['ports'] == ['127.0.0.1:3000:3000']


def test_species_panels_show_the_same_count_as_storage(store):
    events = [detection('2026-11-17T10:00:00Z'), detection('2026-11-17T10:00:03Z'),
              detection('2026-11-17T11:30:00Z', 'Parus major', .91)]
    for event in events + events:  # QoS 1 redelivery: duplicates must not be counted
        store.insert('detection', event)
    store.insert('detection', detection('2026-10-01T10:00:00Z', 'Erithacus rubecula'))  # outside the range
    stored = dict(store.db.execute("SELECT species, count(*) FROM events WHERE kind='detection' "
                                   "AND observed_at_ms >= ? AND observed_at_ms < ? GROUP BY 1", (FROM, TO)).fetchall())
    shown = {row['species']: row['detections'] for row in run(store.db, 'detections_by_species')}
    assert shown == stored == {'Turdus merula': 2, 'Parus major': 1}
    assert run(store.db, 'detections_total') == [{'detections': 3}]
    assert run(store.db, 'species_total') == [{'species': 2}]
    assert sum(row['detections'] for row in run(store.db, 'detections_per_hour')) == 3
    assert [row['event_id'] for row in run(store.db, 'latest_detections')] == [e['event_id'] for e in reversed(events)]


def test_failed_readings_are_gaps_with_their_quality_never_zero(store):
    store.insert('environment', new_environment(station_id='station-01', observed_at='2026-11-17T10:00:00Z', readings={
        'temperature': reading(12.5, 'degC'), 'humidity': reading(None, 'percent', 'error'),
        'pressure': reading(1002.8, 'hPa'), 'light': reading(640, 'raw')}))
    assert run(store.db, 'temperature')[0]['value'] == 12.5
    assert run(store.db, 'humidity') == [{'time': 1794909600, 'value': None}]
    latest = {row['metric']: row for row in run(store.db, 'latest_readings')}
    assert latest['humidity']['value'] is None and latest['humidity']['quality'] == 'error'
    assert {m: row['unit'] for m, row in latest.items()} == {
        'temperature': 'degC', 'humidity': 'percent', 'pressure': 'hPa', 'light': 'raw'}
    # A lux reading is not drawn on the raw panel.
    store.insert('environment', new_environment(station_id='station-01', observed_at='2026-11-17T10:00:30Z',
                                                readings={'light': reading(300, 'lux')}))
    assert [row['value'] for row in run(store.db, 'light_raw')] == [640]


def test_health_panel_lists_each_service_with_status_and_last_update(store):
    store.insert('health', new_health(station_id='station-01', observed_at='2026-11-17T10:00:00Z',
                                      services={'station': 'healthy', 'broker': 'healthy'}, cpu_percent=20.0))
    store.insert('health', new_health(station_id='station-01', observed_at='2026-11-17T10:00:30Z',
                                      services={'station': 'failed', 'broker': 'healthy'}, cpu_percent=None,
                                      cpu_temperature_c=51.5, memory_used_bytes=10, disk_free_bytes=20))
    rows = run(store.db, 'service_status')
    assert [(r['service'], r['status'], r['last_update']) for r in rows] == [
        ('broker', 'healthy', 1794909630), ('station', 'failed', 1794909630)]
    assert all(r['age_seconds'] > builder.STALE_S for r in rows)  # an old event is visibly stale
    assert [r['value'] for r in run(store.db, 'cpu_percent')] == [20.0, None]
    assert run(store.db, 'cpu_temperature_c')[-1]['value'] == 51.5
    for service, status, at in (('sensors', 'online', '2026-11-17T09:00:00Z'), ('sensors', 'offline', '2026-11-17T09:30:00Z')):
        store.insert('availability', availability(station_id='station-01', service=service, status=status, observed_at=at),
                     received_at=at)
    assert [(r['service'], r['status']) for r in run(store.db, 'mqtt_availability')] == [('sensors', 'offline')]


def test_daily_panels_distinguish_zero_detections_from_no_data(store):
    from datetime import date
    store.insert('detection', detection('2026-11-15T10:00:00Z'))
    store.insert('environment', new_environment(station_id='station-01', observed_at='2026-11-17T10:00:00Z',
                                                readings={'temperature': reading(12, 'degC')}))
    for day in (15, 16, 17):  # the 16th has no event at all
        store.project_day('station-01', date(2026, 11, day))
    coverage = {row['day']: row for row in run(store.db, 'daily_coverage')}
    assert list(coverage) == ['2026-11-17', '2026-11-15']  # no row for the day without data
    assert coverage['2026-11-17']['detections'] == 0 and coverage['2026-11-17']['minutes_with_data'] == 1
    assert coverage['2026-11-15']['detections'] == 1 and coverage['2026-11-15']['minutes_in_day'] == 1440
    bars = run(store.db, 'daily_detections')
    # Bars sit at the UTC start of the local day (CET: 23:00 UTC of the previous day).
    assert [(datetime.fromtimestamp(r['time'], timezone.utc).isoformat(), r['detections']) for r in bars] == [
        ('2026-11-14T23:00:00+00:00', 1), ('2026-11-16T23:00:00+00:00', 0)]
    assert run(store.db, 'daily_temperature')[-1] == {'time': bars[-1]['time'], 'min': 12.0, 'mean': 12.0, 'max': 12.0}


def test_preview_data_is_labelled_synthetic_and_readable_from_a_read_only_copy(tmp_path):
    seeder = load('seed_dashboard_demo')
    path = tmp_path / 'preview' / 'events.sqlite'
    path.parent.mkdir()
    counts = seeder.seed(path, now=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc), days=1, step_seconds=600)
    assert counts['environment'] and counts['health'] and counts['daily_summaries']
    assert seeder.main([str(path)]) == 1  # never writes into an existing database
    assert sorted(p.name for p in path.parent.iterdir()) == ['events.sqlite']  # no -wal/-shm left behind
    path.chmod(0o444)
    db = sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    try:
        assert {r[0] for r in db.execute('SELECT DISTINCT station_id FROM events')} == {'synthetic-01'}
        assert {r[0] for r in db.execute("SELECT DISTINCT json_extract(payload,'$.model.version') FROM detections")} <= {'synthetic-preview'}
        for panel in PANELS:
            db.execute(panel['targets'][0]['rawQueryText'].replace('$__from', FROM).replace('$__to', TO)).fetchall()
        assert any(row['value'] is None for row in run(db, 'light_raw'))  # the seeded sensor failure is a gap
    finally:
        db.close()


def test_per_species_series_is_fetched_as_a_table_and_split_in_grafana():
    # As a time series query the data source fails on an empty range
    # ("can not convert to wide series") instead of showing "No data".
    panel = next(p for p in PANELS if p['title'] == 'Detections per hour by species')
    assert panel['targets'][0]['queryType'] == 'table'
    assert panel['transformations'] == [{'id': 'prepareTimeSeries', 'options': {'format': 'multi'}}]


def test_dashboards_work_as_tabs_with_an_explanation_on_each():
    assert set(DASHBOARDS) == {f'{name}.json' for name in
                               ('txori', 'txori-environment', 'txori-birds', 'txori-health', 'txori-trends')}
    assert OVERVIEW['uid'] == 'txori-kantua'  # the home page keeps its address
    titles = [d['title'] for d in DASHBOARDS.values()]
    assert sorted(titles) == sorted(set(titles)) and all(t[0].isdigit() for t in titles)  # buttons in order
    for name, dashboard in DASHBOARDS.items():
        assert dashboard['links'] == builder.NAVIGATION, name
        assert builder.TAG in dashboard['tags'] and dashboard['links'][0]['keepTime'] is True
        first = dashboard['panels'][0]
        assert first['type'] == 'text' and first['gridPos']['y'] == 0 and len(first['options']['content']) > 80, name
        assert 'datasource' not in first
    # Everything the overview shows is also in a section, with the same query.
    by_title = {p['title']: p['targets'][0]['rawQueryText'] for p in SECTION_PANELS}
    for panel in OVERVIEW['panels']:
        if panel['type'] != 'text':
            assert by_title[panel['title']] == panel['targets'][0]['rawQueryText'], panel['title']
