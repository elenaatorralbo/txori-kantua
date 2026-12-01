#!/usr/bin/env python3
"""Trace environmental events through the pipeline for the demonstration (#23).

For each stored environment event of a time window it prints one Markdown row
that links the stages by ``event_id``:

* **published**: the publisher log line of that event (``--journal``), with
  whether the broker confirmed it;
* **stored**: ``observed_at`` and ``received_at`` in SQLite and their difference;
* **dashboard**: the readings returned by the ``environment_readings`` view,
  the same one the Grafana panels query.

The database is opened read-only. Only metadata is printed: identifiers, UTC
timestamps and sensor values. Nothing here proves that a person saw the panel:
the screenshot or video of the dashboard is still part of the evidence.

    python tools/trace_pipeline.py --db /var/lib/txori-kantua/events.sqlite \\
        --from 2026-12-02T16:00:00Z --to 2026-12-02T16:10:00Z --journal sensors.log
"""
from __future__ import annotations

import argparse
import re
import sys

from txori_kantua.messaging.timestamps import from_epoch_ms, to_epoch_ms
from txori_kantua.storage import connect_reader

METRICS = ('temperature', 'humidity', 'pressure', 'light')
LOG_LINE = re.compile(r'environment event_id=(?P<id>[0-9a-f-]{36}) accepted=(?P<accepted>\w+) confirmed=(?P<confirmed>\w+)')


def published(lines):
    """event_id -> 'confirmed' / 'unconfirmed' / 'dropped' from publisher log lines."""
    found = {}
    for line in lines:
        match = LOG_LINE.search(line)
        if match:
            found[match['id']] = ('dropped' if match['accepted'] != 'True' else
                                  'confirmed' if match['confirmed'] == 'True' else 'unconfirmed')
    return found


def trace(database, start, end, *, station=None, journal=None):
    """Rows for environment events with ``start <= observed_at < end`` (UTC timestamps)."""
    start_ms, end_ms = to_epoch_ms(start), to_epoch_ms(end)
    if start_ms >= end_ms:
        raise ValueError('--from must precede --to')
    clauses, params = ['observed_at_ms>=?', 'observed_at_ms<?'], [start_ms, end_ms]
    if station:
        clauses.append('station_id=?'); params.append(station)
    db = connect_reader(database)
    try:
        events = db.execute('SELECT event_id,station_id,observed_at_ms,received_at_ms FROM environment_events '
                            'WHERE ' + ' AND '.join(clauses) + ' ORDER BY observed_at_ms,event_id', params).fetchall()
        rows = []
        for event in events:
            readings = {r['metric']: r for r in db.execute(
                'SELECT metric,value,unit,quality FROM environment_readings WHERE event_id=?', (event['event_id'],))}
            rows.append({
                'event_id': event['event_id'], 'station_id': event['station_id'],
                'observed_at': from_epoch_ms(event['observed_at_ms']),
                'received_at': from_epoch_ms(event['received_at_ms']),
                'stored_after_ms': event['received_at_ms'] - event['observed_at_ms'],
                'published': None if journal is None else journal.get(event['event_id'], 'not in log'),
                'readings': {m: (readings[m]['value'], readings[m]['unit'], readings[m]['quality'])
                             for m in METRICS if m in readings},
            })
        return rows
    finally:
        db.close()


def cell(reading):
    if reading is None:
        return 'absent'
    value, unit, quality = reading
    return f'{value:g} {unit}' if quality == 'ok' and value is not None else f'no data ({quality})'


def markdown(rows, *, refresh_seconds=30):
    with_log = any(row['published'] is not None for row in rows)
    head = ['event_id', 'observed_at (UTC)'] + (['published'] if with_log else []) + \
           ['received_at (UTC)', 'stored after'] + list(METRICS)
    out = ['| ' + ' | '.join(head) + ' |', '|' + '---|' * len(head)]
    for row in rows:
        cells = [f"`{row['event_id']}`", row['observed_at']] + ([row['published']] if with_log else []) + \
                [row['received_at'], f"{row['stored_after_ms'] / 1000:.3f} s"] + \
                [cell(row['readings'].get(m)) for m in METRICS]
        out.append('| ' + ' | '.join(cells) + ' |')
    out.append('')
    if rows:
        worst = max(row['stored_after_ms'] for row in rows) / 1000
        out.append(f'{len(rows)} events. Slowest observation-to-storage: {worst:.3f} s. '
                   f'With a dashboard refresh of {refresh_seconds} s the panel shows a stored reading at most '
                   f'{worst + refresh_seconds:.1f} s after it was observed. Both clocks are the station clock; '
                   'a negative or very large value means the clock changed during the test.')
    else:
        out.append('No environment events stored in this window.')
    return '\n'.join(out)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--db', required=True, help='SQLite event database (opened read-only)')
    p.add_argument('--from', dest='start', required=True, help='UTC timestamp, included, e.g. 2026-12-02T16:00:00Z')
    p.add_argument('--to', dest='end', required=True, help='UTC timestamp, excluded')
    p.add_argument('--station', help='limit to one station_id')
    p.add_argument('--journal', help="publisher log file ('-' for stdin), e.g. journalctl output of the sensors service")
    p.add_argument('--refresh-seconds', type=int, default=30, help='dashboard refresh interval used for the bound')
    args = p.parse_args(argv)
    journal = None
    if args.journal:
        stream = sys.stdin if args.journal == '-' else open(args.journal, encoding='utf-8', errors='replace')
        with stream:
            journal = published(stream)
    try:
        rows = trace(args.db, args.start, args.end, station=args.station, journal=journal)
    except Exception as exc:  # report without a traceback: paths and SQL stay out of the evidence
        print(f'trace failed: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(markdown(rows, refresh_seconds=args.refresh_seconds))
    return 0


if __name__ == '__main__':
    sys.exit(main())
