#!/usr/bin/env python3
"""Run every panel of the provisioned dashboards through a live Grafana (#21).

    python tools/check_dashboard.py --grafana http://127.0.0.1:3000 \\
        --db /var/lib/txori-kantua/events.sqlite

It reads each dashboard of ``dashboards/txori*.json`` back from Grafana (so it
checks what was imported, not the files in the repository), sends each panel
query through the data source proxy exactly as the browser does and prints one
Markdown row per panel. With ``--db`` it also compares the species counts shown
by Grafana with the same range counted directly in SQLite. Exit code 1 if a
panel fails, a dashboard is missing, its panels differ from the file or a count
differs.

Needs a Grafana user allowed to view the dashboard: anonymous viewer access,
a service-account token in the ``GRAFANA_TOKEN`` environment variable, or a
user and password in ``GRAFANA_USER`` and ``GRAFANA_PASSWORD`` (such as the
read-only ``demo`` account created by deploy/grafana/install_grafana.sh).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

EXPECTED = sorted((Path(__file__).resolve().parents[1] / 'dashboards').glob('txori*.json'))
SPANS = {'30d': 30 * 86400_000}


def call(base, path, body=None):
    headers = {'Content-Type': 'application/json'}
    if os.environ.get('GRAFANA_TOKEN'):
        headers['Authorization'] = 'Bearer ' + os.environ['GRAFANA_TOKEN']
    elif os.environ.get('GRAFANA_USER'):
        pair = f"{os.environ['GRAFANA_USER']}:{os.environ.get('GRAFANA_PASSWORD', '')}"
        headers['Authorization'] = 'Basic ' + base64.b64encode(pair.encode()).decode()
    request = urllib.request.Request(base.rstrip('/') + path, json.dumps(body).encode() if body else None, headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            return json.load(exc)
        except ValueError:
            return {'message': f'HTTP {exc.code}'}


def run_panel(base, panel, start, end):
    """(rows, columns, error) of the first frame returned for a panel."""
    reply = call(base, '/api/ds/query', {'queries': [panel['targets'][0]], 'from': str(start), 'to': str(end)})
    result = reply.get('results', {}).get('A', {})
    if result.get('error') or 'results' not in reply:
        return 0, {}, result.get('error') or reply.get('message') or 'no result'
    frames = result.get('frames', [])
    columns, rows = {}, 0
    for frame in frames:
        values = frame['data']['values']
        rows = max(rows, len(values[0]) if values else 0)
        for field, column in zip(frame['schema']['fields'], values):
            columns.setdefault(field['name'], column)
    return rows, columns, None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--grafana', default='http://127.0.0.1:3000')
    parser.add_argument('--db', help='event database, to compare the species counts (opened read-only)')
    parser.add_argument('--hours', type=float, default=6, help='range used for the panels that follow the time picker')
    args = parser.parse_args(argv)

    health = call(args.grafana, '/api/health')
    plugin = call(args.grafana, '/api/plugins/frser-sqlite-datasource/settings')
    end = int(time.time() * 1000)
    start = end - int(args.hours * 3600_000)
    failures = 0
    species = {}

    print(f"- **Grafana:** {health.get('version', 'unknown')}; SQLite data source "
          f"{plugin.get('info', {}).get('version', 'unknown')}")
    print(f"- **Range:** last {args.hours:g} h, ending {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(end / 1000))}")
    for path in EXPECTED:
        wanted = json.loads(path.read_text())
        reply = call(args.grafana, f"/api/dashboards/uid/{wanted['uid']}")
        if 'dashboard' not in reply:
            print(f"\n**{path.name}:** NOT FOUND in Grafana ({reply.get('message')})")
            failures += 1
            continue
        panels = [p for p in reply['dashboard']['panels'] if p['type'] not in ('row', 'text')]
        expected = [p['title'] for p in wanted['panels'] if p['type'] not in ('row', 'text')]
        same = [p['title'] for p in panels] == expected
        failures += not same
        print(f"\n**{reply['dashboard']['title']}** (`{path.name}`): panels equal to the file: "
              f"{'yes' if same else 'NO'} ({len(panels)} panels)\n")
        print('| Panel | Unit | Rows | Result |')
        print('|---|---|---|---|')
        for panel in panels:
            span_start = end - SPANS[panel['timeFrom']] if panel.get('timeFrom') else start
            rows, columns, error = run_panel(args.grafana, panel, span_start, end)
            failures += bool(error)
            unit = panel.get('fieldConfig', {}).get('defaults', {}).get('unit') or 'per column'
            print(f"| {panel['title']} | {unit} | {rows} | {'ERROR: ' + error if error else 'ok' if rows else 'ok, no data'} |")
            if panel['title'] == 'Detections by species' and not error:
                species = dict(zip(columns.get('species', []), columns.get('detections', [])))

    if args.db:
        db = sqlite3.connect(f'{Path(args.db).resolve().as_uri()}?mode=ro', uri=True)
        try:
            stored = dict(db.execute('SELECT scientific_name, count(*) FROM detections WHERE observed_at_ms >= ? '
                                     'AND observed_at_ms < ? GROUP BY 1', (start, end)).fetchall())
        finally:
            db.close()
        equal = stored == species
        failures += not equal
        print(f"\nSpecies counts, dashboard against storage for the same range: "
              f"**{'equal' if equal else 'DIFFERENT'}** ({sum(stored.values())} detections, {len(stored)} species)")
        if not equal:
            print(f'\n- dashboard: {species}\n- storage: {stored}')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
