"""Synthetic check of the demonstration trace tool; not physical evidence (#23)."""
import importlib.util
from pathlib import Path

import pytest

from txori_kantua.messaging.events import new_environment, reading
from txori_kantua.storage import Store

spec = importlib.util.spec_from_file_location('trace_pipeline', Path(__file__).parents[1] / 'tools' / 'trace_pipeline.py')
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def stored(tmp_path):
    store = Store(tmp_path / 'events.sqlite')
    events = [
        new_environment(station_id='station-01', observed_at='2026-12-02T16:00:00Z', readings={
            'temperature': reading(18.5, 'degC'), 'light': reading(640, 'raw')}),
        new_environment(station_id='station-01', observed_at='2026-12-02T16:00:30Z', readings={
            'temperature': reading(None, 'degC', 'error'), 'light': reading(12, 'raw')}),
        new_environment(station_id='station-01', observed_at='2026-12-02T16:10:00Z', readings={
            'light': reading(700, 'raw')}),
    ]
    for event, received in zip(events, ('2026-12-02T16:00:00.250Z', '2026-12-02T16:00:31.500Z', '2026-12-02T16:10:01Z')):
        store.insert('environment', event, received_at=received)
    store.close()
    return tmp_path / 'events.sqlite', events


def test_trace_links_log_storage_and_dashboard_view_by_event_id(tmp_path):
    database, events = stored(tmp_path)
    journal = tool.published([
        f"INFO:root:environment event_id={events[0]['event_id']} accepted=True confirmed=True quality=temperature:ok",
        'unrelated line',
    ])
    rows = tool.trace(database, '2026-12-02T16:00:00Z', '2026-12-02T16:10:00Z', journal=journal)
    assert [r['event_id'] for r in rows] == [e['event_id'] for e in events[:2]]  # end is excluded
    assert [r['published'] for r in rows] == ['confirmed', 'not in log']
    assert [r['stored_after_ms'] for r in rows] == [250, 1500]
    assert rows[0]['readings'] == {'temperature': (18.5, 'degC', 'ok'), 'light': (640, 'raw', 'ok')}
    text = tool.markdown(rows)
    assert '18.5 degC' in text and '640 raw' in text
    assert 'no data (error)' in text and 'absent' in text  # never shown as 0
    assert 'Slowest observation-to-storage: 1.500 s' in text and 'at most 31.5 s' in text


def test_empty_window_reversed_range_and_cli(tmp_path, capsys):
    database, _ = stored(tmp_path)
    assert 'No environment events' in tool.markdown(tool.trace(database, '2026-12-03T00:00:00Z', '2026-12-03T01:00:00Z'))
    with pytest.raises(ValueError):
        tool.trace(database, '2026-12-03T00:00:00Z', '2026-12-02T00:00:00Z')
    assert tool.main(['--db', str(database), '--from', '2026-12-02T16:00:00Z', '--to', '2026-12-02T17:00:00Z']) == 0
    assert capsys.readouterr().out.count('`') == 6
    assert tool.main(['--db', str(tmp_path / 'missing.sqlite'), '--from', '2026-12-02T16:00:00Z',
                      '--to', '2026-12-02T17:00:00Z']) == 1


def test_trace_never_writes_to_the_database(tmp_path):
    database, _ = stored(tmp_path)
    before = database.read_bytes()
    tool.trace(database, '2026-12-02T00:00:00Z', '2026-12-03T00:00:00Z')
    assert database.read_bytes() == before
