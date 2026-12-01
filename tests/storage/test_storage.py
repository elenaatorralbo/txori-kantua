import json
import sqlite3
from datetime import date, datetime, timezone

import pytest
from txori_kantua.storage import Store, connect_reader
from txori_kantua.messaging.events import new_detection, new_environment, new_health, reading


def detection(**kw):
    args=dict(station_id='station-01',scientific_name='Turdus merula',confidence=.8,
              observed_at='2026-11-17T10:00:00Z',window_end='2026-11-17T10:00:03Z',
              model_name='BirdNET',model_version='synthetic-test')
    args.update(kw)
    return new_detection(**args)


def test_duplicate_restart_backup_restore(tmp_path):
    path=tmp_path/'db.sqlite'; store=Store(path); event=detection()
    assert [store.insert('detection',event) for _ in range(3)] == [True,False,False]
    before=store.db.execute('SELECT received_at_ms FROM events').fetchone()[0]
    store.close(); store=Store(path)
    assert not store.insert('detection',event)
    assert store.db.execute('SELECT received_at_ms FROM events').fetchone()[0] == before
    backup=tmp_path/'backup.sqlite'; store.backup(backup); store.close()
    restored=Store(backup)
    assert restored.db.execute('SELECT count(*) FROM detections').fetchone()[0] == 1
    assert restored.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    restored.close()
    db=connect_reader(path)
    with pytest.raises(sqlite3.OperationalError):
        db.execute('DELETE FROM events')
    db.close()


def test_invalid_and_collision_leave_original_intact(tmp_path):
    store=Store(tmp_path/'db'); event=detection(); store.insert('detection',event)
    with pytest.raises(ValueError):
        store.insert('detection',dict(event,confidence=.9))
    from txori_kantua.messaging.errors import MessagingError
    with pytest.raises(MessagingError):
        store.ingest('txori/v1/station-01/detections',b'{"audio":"private"}')
    assert store.db.execute('SELECT count(*) FROM events').fetchone()[0] == 1
    store.close()


def test_retention_defers_until_projection_and_preserves_summary(tmp_path):
    store=Store(tmp_path/'db')
    event=new_environment(station_id='station-01',observed_at='2026-01-10T10:00:00Z',
                          readings={'temperature':reading(12,'degC')})
    store.insert('environment',event)
    now=datetime(2026,11,17,tzinfo=timezone.utc)
    assert store.purge(now=now) == {'deleted':0,'deferred':1}
    store.project_day('station-01',date(2026,1,10))
    assert store.purge(now=now) == {'deleted':1,'deferred':0}
    saved=json.loads(store.db.execute('SELECT payload FROM daily_summaries').fetchone()[0])
    assert saved['environment']['temperature']['mean']==12
    store.close()


def test_late_observation_cannot_destroy_archived_daily_projection(tmp_path):
    store=Store(tmp_path/'db')
    event=new_environment(station_id='station-01',observed_at='2026-01-10T10:00:00Z',
                          readings={'temperature':reading(12,'degC')})
    store.insert('environment',event)
    store.maintain(now=datetime(2026,11,17,tzinfo=timezone.utc))
    original=store.db.execute('SELECT payload FROM daily_summaries').fetchone()[0]
    late=new_environment(station_id='station-01',observed_at=event['observed_at'],
                         readings={'temperature':reading(30,'degC')})
    with pytest.raises(ValueError,match='archived'): store.insert('environment',late)
    store.project_day('station-01',date(2026,1,10))
    assert store.db.execute('SELECT payload FROM daily_summaries').fetchone()[0]==original
    store.close()


def saved_days(store):
    return {row['day']: json.loads(row['payload']) for row in
            store.db.execute('SELECT day,payload FROM daily_summaries ORDER BY day')}


def test_refresh_keeps_current_day_projection_equal_to_storage(tmp_path):
    store=Store(tmp_path/'db'); now=datetime(2026,11,17,12,tzinfo=timezone.utc)
    store.insert('detection',detection())
    assert store.refresh_projections(now=now) == [('station-01','2026-11-17')]
    assert saved_days(store)['2026-11-17']['detections_total'] == 1
    # A new event of the current day keeps the saved row (dashboards keep seeing
    # today); the next refresh rewrites it with the new event.
    store.insert('detection',detection(observed_at='2026-11-17T10:00:03Z',window_end='2026-11-17T10:00:06Z',
                                       scientific_name='Parus major'), received_at='2026-11-17T10:00:04Z')
    assert saved_days(store)['2026-11-17']['detections_total'] == 1
    assert store.refresh_projections(now=now) == [('station-01','2026-11-17')]
    day=saved_days(store)['2026-11-17']
    stored=store.db.execute('SELECT count(*) FROM detections').fetchone()[0]
    assert day['detections_total'] == stored == 2
    assert {s['scientific_name'] for s in day['species']} == {'Turdus merula','Parus major'}
    store.close()


def test_refresh_catches_up_old_days_bounded_and_leaves_empty_days_absent(tmp_path):
    store=Store(tmp_path/'db'); now=datetime(2026,11,17,12,tzinfo=timezone.utc)
    for day in ('2026-11-13','2026-11-15','2026-11-17'):
        store.insert('health',new_health(station_id='station-01',observed_at=day+'T10:00:00Z',
                                         services={'station':'healthy'}))
    assert store.refresh_projections(now=now,limit=2) == [('station-01','2026-11-17'),('station-01','2026-11-15')]
    # Today is rewritten on every call and uses one of the two slots.
    assert store.refresh_projections(now=now,limit=2) == [('station-01','2026-11-17'),('station-01','2026-11-13')]
    days=saved_days(store)
    # 14 and 16 November had no event: no row at all, not a row with zeros.
    assert list(days) == ['2026-11-13','2026-11-15','2026-11-17']
    # Telemetry without detections: zero detections, but with coverage.
    assert days['2026-11-15']['detections_total'] == 0
    assert days['2026-11-15']['coverage']['minutes_with_data'] == 1
    with pytest.raises(ValueError): store.refresh_projections(limit=0)
    store.close()


def test_refresh_does_not_touch_a_sealed_day(tmp_path):
    store=Store(tmp_path/'db')
    store.insert('environment',new_environment(station_id='station-01',observed_at='2026-01-10T10:00:00Z',
                                               readings={'temperature':reading(12,'degC')}))
    now=datetime(2026,11,17,tzinfo=timezone.utc)
    store.maintain(now=now)
    original=store.db.execute('SELECT payload,sealed FROM daily_summaries').fetchone()
    assert original['sealed'] == 1
    store.insert('detection',detection())
    store.refresh_projections(now=now,limit=31)
    assert store.db.execute("SELECT payload FROM daily_summaries WHERE day='2026-01-10'").fetchone()[0] == original['payload']
    store.close()


def test_late_event_of_a_past_day_drops_its_row_and_refresh_rebuilds_it(tmp_path):
    store=Store(tmp_path/'db'); now=datetime(2026,11,17,12,tzinfo=timezone.utc)
    store.insert('detection',detection(observed_at='2026-11-16T10:00:00Z',window_end='2026-11-16T10:00:03Z'),
                 received_at='2026-11-16T10:00:01Z')
    store.refresh_projections(now=now)
    assert saved_days(store)['2026-11-16']['detections_total'] == 1
    store.insert('detection',detection(observed_at='2026-11-16T11:00:00Z',window_end='2026-11-16T11:00:03Z',
                                       scientific_name='Parus major'), received_at='2026-11-17T09:00:00Z')
    assert '2026-11-16' not in saved_days(store)  # stale row dropped, never shown with old counts
    store.refresh_projections(now=now)
    assert saved_days(store)['2026-11-16']['detections_total'] == 2
    store.close()
