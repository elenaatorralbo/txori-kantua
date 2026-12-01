#!/usr/bin/env python3
"""Create a database of SYNTHETIC events to preview the dashboard without a Pi (#21).

    python tools/seed_dashboard_demo.py /tmp/txori-preview/events.sqlite

Everything it writes belongs to station ``synthetic-01`` and to the model
``synthetic-preview``, so it cannot be mistaken for station data. It refuses
to write into an existing file: never point it at the database of the Pi.
The events go through the same contract validation and storage code as real
ones; the values are a deterministic pattern, not measurements.
"""
from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from txori_kantua.messaging.events import availability, new_detection, new_environment, new_health, reading
from txori_kantua.storage import Store

STATION = 'synthetic-01'
SPECIES = ('Turdus merula', 'Erithacus rubecula', 'Parus major', 'Cyanistes caeruleus')


def seed(path: Path, *, now: datetime | None = None, days: int = 3, step_seconds: int = 30) -> dict:
    if path.exists():
        raise FileExistsError(f'{path} already exists; choose a new file')
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    store = Store(path)
    counts = {'environment': 0, 'health': 0, 'detection': 0}
    try:
        steps = days * 86400 // step_seconds
        # One whole day without any event (station off) and a two-hour sensor failure.
        outage = (now - timedelta(days=2), now - timedelta(days=1))
        sensor_fault = (now - timedelta(hours=3), now - timedelta(hours=1))
        for i in range(steps, -1, -1):
            at = now - timedelta(seconds=i * step_seconds)
            if outage[0] <= at < outage[1]:
                continue
            hour = at.hour + at.minute / 60
            daylight = max(0.0, math.sin((hour - 6) / 12 * math.pi))
            broken = sensor_fault[0] <= at < sensor_fault[1]
            readings = {
                'temperature': reading(round(11 + 6 * daylight + math.sin(i / 40) * 0.3, 2), 'degC'),
                'humidity': reading(round(78 - 25 * daylight, 1), 'percent'),
                'pressure': reading(round(1013 + 4 * math.sin(i / 900), 2), 'hPa'),
                'light': reading(None, 'raw', 'error') if broken else reading(round(20 + 900 * daylight), 'raw'),
            }
            store.insert('environment', new_environment(station_id=STATION, observed_at=at, readings=readings),
                         received_at=at + timedelta(milliseconds=180))
            counts['environment'] += 1
            store.insert('health', new_health(
                station_id=STATION, observed_at=at,
                services={'station': 'healthy', 'broker': 'healthy', 'ingest': 'degraded' if broken else 'healthy'},
                cpu_percent=round(18 + 40 * daylight + 5 * math.sin(i / 7), 1),
                memory_used_bytes=int((1.1 + 0.4 * daylight) * 1024**3),
                cpu_temperature_c=round(48 + 14 * daylight, 1),
                disk_free_bytes=int(21.5 * 1024**3) - i * 1000, uptime_seconds=(steps - i) * step_seconds),
                received_at=at + timedelta(milliseconds=200))
            counts['health'] += 1
            # Birds sing around dawn and dusk; none at night.
            activity = max(0.0, math.sin((hour - 6) / 3 * math.pi)) if 6 <= hour < 9 or 17 <= hour < 20 else 0.05 * daylight
            if (i * 2654435761) % 1000 < activity * 120:
                name = SPECIES[(i * 7) % len(SPECIES) if (i % 5) else 0]
                start = at.replace(second=at.second - at.second % 3)
                store.insert('detection', new_detection(
                    station_id=STATION, scientific_name=name, confidence=round(0.55 + ((i * 37) % 40) / 100, 2),
                    observed_at=start, window_end=start + timedelta(seconds=3),
                    model_name='BirdNET', model_version='synthetic-preview'),
                    received_at=at + timedelta(milliseconds=900))
                counts['detection'] += 1
        for service, status, ago in (('sensors', 'online', 3), ('ingest', 'online', 3), ('monitor', 'online', 3),
                                     ('inference', 'offline', 1)):
            store.insert('availability', availability(station_id=STATION, service=service, status=status,
                                                      observed_at=now - timedelta(hours=ago)),
                         received_at=now - timedelta(hours=ago))
        # Daily summaries as ingest would save them, so the trend panels have rows.
        projected = 0
        day = (now - timedelta(days=days + 1)).date()
        while day <= (now + timedelta(days=1)).date():
            projected += len(store.project_day(STATION, day))
            day += timedelta(days=1)
        counts['daily_summaries'] = projected
        # A static snapshot nobody writes to: without a writer there are no -wal/-shm
        # files, and a WAL database cannot then be opened from a read-only mount.
        store.db.execute('PRAGMA journal_mode=DELETE')
    finally:
        store.close()
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('database', type=Path, help='new SQLite file to create')
    parser.add_argument('--days', type=int, default=3, choices=range(1, 15), metavar='1..14')
    args = parser.parse_args(argv)
    try:
        counts = seed(args.database, days=args.days)
    except FileExistsError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f'SYNTHETIC preview data for station {STATION}: {counts}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
