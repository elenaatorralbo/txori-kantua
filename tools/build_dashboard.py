#!/usr/bin/env python3
"""Generate the Grafana dashboards and their query reference (issue #21).

    python tools/build_dashboard.py            # rewrite dashboards/txori*.json and queries.sql
    python tools/build_dashboard.py --check    # exit 1 if the committed files are out of date

The station is shown as five linked dashboards that work as tabs: an
overview (``txori.json``, the home page) and one per section. Each opens with
a short note that says what it shows and how to read it, and the buttons at
the top move between them keeping the time range. They are defined here so
that every panel has its unit, its "no data" behaviour and its query in one
reviewable place; the JSON in ``dashboards/`` is what Grafana provisions or
imports. ADR 0004 requires the
SQL to be stored next to the export: ``dashboards/queries.sql`` is written from
the same definitions.

All queries read the SQLite views of ``txori_kantua.storage`` and nothing else.
Time columns are Unix seconds; ``$__from``/``$__to`` are Grafana's range in
milliseconds.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARDS = ROOT / 'dashboards'
TAG = 'txori-kantua'
QUERIES = ROOT / 'dashboards' / 'queries.sql'
DATASOURCE = {'type': 'frser-sqlite-datasource', 'uid': 'txori-sqlite'}

RANGE = 'observed_at_ms >= $__from AND observed_at_ms < $__to'
NOW_S = "CAST(strftime('%s','now') AS INTEGER)"
#: Events arrive every 30 s; a silence longer than this is drawn as a gap.
GAP_MS = 90_000
#: A health event older than this is stale (four missed 30 s intervals).
STALE_S = 120


def environment(metric: str, unit: str | None = None) -> str:
    only = f" AND unit = '{unit}'" if unit else ''
    return ("SELECT observed_at_ms / 1000 AS time, CASE WHEN quality = 'ok' THEN value END AS value "
            f"FROM environment_readings WHERE metric = '{metric}'{only} AND {RANGE} ORDER BY observed_at_ms")


def health(field: str) -> str:
    return (f"SELECT observed_at_ms / 1000 AS time, json_extract(payload, '$.{field}') AS value "
            f"FROM health_events WHERE {RANGE} ORDER BY observed_at_ms")


#: English common name of a detection, from the BirdNET labels of every species the
#: filter can let through (src/txori_kantua/species_names.json). Unknown names
#: fall back to the scientific name.
NAMES = json.loads((ROOT / 'src' / 'txori_kantua' / 'species_names.json').read_text(encoding='utf-8'))
BIRD = ('CASE scientific_name ' + ' '.join(
    "WHEN '{}' THEN '{}'".format(k, v['en'].replace("'", "''")) for k, v in sorted(NAMES.items()))
    + ' ELSE scientific_name END')

DAY_TIME = "CAST(strftime('%s', json_extract(payload, '$.start_utc')) AS INTEGER)"
DAY_RANGE = ("day >= date($__from / 1000, 'unixepoch', '-1 day') "
             "AND day <= date($__to / 1000, 'unixepoch', '+1 day')")

SQL = {
    'latest_readings': (
        "SELECT metric, CASE WHEN quality = 'ok' THEN value END AS value, unit, quality, "
        f"observed_at_ms / 1000 AS time, {NOW_S} - observed_at_ms / 1000 AS age_seconds "
        "FROM environment_readings WHERE event_id = "
        "(SELECT event_id FROM environment_events ORDER BY observed_at_ms DESC LIMIT 1) ORDER BY metric"),
    'temperature': environment('temperature'),
    'humidity': environment('humidity'),
    'pressure': environment('pressure'),
    'light_raw': environment('light', 'raw'),
    'detections_total': f"SELECT count(*) AS detections FROM detections WHERE {RANGE}",
    'species_total': f"SELECT count(DISTINCT scientific_name) AS species FROM detections WHERE {RANGE}",
    'detections_by_species': (
        f"SELECT {BIRD} AS bird, scientific_name AS species, count(*) AS detections, "
        "round(max(confidence), 2) AS max_confidence, "
        f"max(observed_at_ms) / 1000 AS last_detected FROM detections WHERE {RANGE} "
        'GROUP BY scientific_name ORDER BY detections DESC, species'),
    'detections_per_hour': (
        f"SELECT (observed_at_ms / 3600000) * 3600 AS time, {BIRD} AS species, count(*) AS detections "
        f"FROM detections WHERE {RANGE} GROUP BY 1, 2 ORDER BY 1, 2"),
    'latest_detections': (
        f"SELECT observed_at_ms / 1000 AS time, {BIRD} AS bird, scientific_name AS species, "
        "round(confidence, 2) AS confidence, "
        f"event_id FROM detections WHERE {RANGE} ORDER BY observed_at_ms DESC LIMIT 200"),
    'service_status': (
        "SELECT s.key AS service, s.value AS status, h.observed_at_ms / 1000 AS last_update, "
        f"{NOW_S} - h.observed_at_ms / 1000 AS age_seconds "
        "FROM health_events h, json_each(h.payload, '$.services') s WHERE h.event_id = "
        "(SELECT event_id FROM health_events ORDER BY observed_at_ms DESC LIMIT 1) ORDER BY service"),
    'mqtt_availability': (
        "SELECT service, status, max(received_at_ms) / 1000 AS last_update "
        "FROM availability_transitions GROUP BY station_id, service ORDER BY service"),
    'cpu_percent': health('cpu_percent'),
    'cpu_temperature_c': health('cpu_temperature_c'),
    'memory_used_bytes': health('memory_used_bytes'),
    'disk_free_bytes': health('disk_free_bytes'),
    'daily_detections': (
        f"SELECT {DAY_TIME} AS time, json_extract(payload, '$.detections_total') AS detections "
        f"FROM daily_summaries WHERE {DAY_RANGE} ORDER BY day"),
    'daily_temperature': (
        f"SELECT {DAY_TIME} AS time, json_extract(payload, '$.environment.temperature.min') AS min, "
        "json_extract(payload, '$.environment.temperature.mean') AS mean, "
        "json_extract(payload, '$.environment.temperature.max') AS max "
        f"FROM daily_summaries WHERE {DAY_RANGE} ORDER BY day"),
    'daily_coverage': (
        "SELECT day, json_extract(payload, '$.detections_total') AS detections, "
        "json_array_length(payload, '$.species') AS species, "
        "json_extract(payload, '$.coverage.minutes_with_data') AS minutes_with_data, "
        "json_extract(payload, '$.coverage.minutes_in_day') AS minutes_in_day, "
        "round(100.0 * json_extract(payload, '$.coverage.minutes_with_data') / "
        "json_extract(payload, '$.coverage.minutes_in_day'), 1) AS telemetry_coverage "
        f"FROM daily_summaries WHERE {DAY_RANGE} ORDER BY day DESC"),
}

NOTES = {
    'latest_readings': 'Last environment event, whatever the time range. A failed reading keeps value NULL.',
    'temperature': 'Failed readings stay NULL: a gap, never a zero. Same query for humidity and pressure.',
    'light_raw': 'Only raw readings (0..1000 per mille of the supply). Lux would need its own panel.',
    'detections_by_species': 'Observations, not individual birds. count(*) is the stored count for the range.',
    'detections_per_hour': 'One series per species; an hour without detections has no bar.',
    'service_status': 'What the monitor declared in its last health event, and how old that event is.',
    'mqtt_availability': 'Last online/offline transition per service, by reception time.',
    'daily_detections': ('Europe/Madrid local days computed by ingest (docs/daily-aggregates.md). '
                         'A day without events has no row: a gap, not a zero.'),
    'daily_coverage': 'Telemetry coverage only; it is not listening time and not a denominator for bird rates.',
}


def target(name: str, *, table: bool = False) -> dict:
    return {'refId': 'A', 'datasource': DATASOURCE, 'queryType': 'table' if table else 'time series',
            'rawQueryText': SQL[name], 'queryText': SQL[name], 'timeColumns': ['time', 'last_update', 'last_detected']}


def steps(*pairs) -> dict:
    return {'mode': 'absolute', 'steps': [{'color': color, 'value': value} for value, color in pairs]}


def mapping(colors: dict[str, str]) -> list[dict]:
    return [{'type': 'value', 'options': {text: {'color': color, 'index': i}
                                          for i, (text, color) in enumerate(colors.items())}}]


def override(field: str, **properties) -> dict:
    return {'matcher': {'id': 'byName', 'options': field},
            'properties': [{'id': key, 'value': value} for key, value in properties.items()]}


class Layout:
    """Assigns ids and grid positions row by row on Grafana's 24-column grid."""

    def __init__(self) -> None:
        self.panels: list[dict] = []
        self.x = self.y = self.height = 0

    def add(self, panel: dict, width: int, height: int) -> None:
        if self.x + width > 24:
            self.x, self.y, self.height = 0, self.y + self.height, 0
        panel = {'id': len(self.panels) + 1, **panel,
                 'gridPos': {'x': self.x, 'y': self.y, 'w': width, 'h': height}}
        if panel['type'] != 'text':
            panel['datasource'] = DATASOURCE
        self.panels.append(panel)
        self.x, self.height = self.x + width, max(self.height, height)


def series(title: str, query: str, *, unit: str, name: str, description: str, thresholds: dict | None = None,
           bars: bool = False, decimals: int | None = None, time_from: str | None = None,
           minimum: float | None = None, maximum: float | None = None, overrides: list | None = None,
           daily: bool = False, long_by: str | None = None, stacked: bool = False) -> dict:
    custom = {'drawStyle': 'bars' if bars else 'line', 'lineWidth': 1, 'fillOpacity': 60 if bars else 8,
              'showPoints': 'always' if daily else 'auto', 'spanNulls': False,
              'thresholdsStyle': {'mode': 'line' if thresholds else 'off'}}
    if stacked:
        custom['stacking'] = {'mode': 'normal', 'group': 'A'}
    if daily:
        custom['insertNulls'] = 36 * 3600 * 1000  # a missing day breaks the line
    elif not bars:
        custom['insertNulls'] = GAP_MS
    defaults = {'unit': unit, 'noValue': 'No data', 'custom': custom, 'color': {'mode': 'palette-classic'}}
    if name:
        defaults['displayName'] = name
    if thresholds:
        defaults['thresholds'] = thresholds
    for key, value in (('decimals', decimals), ('min', minimum), ('max', maximum)):
        if value is not None:
            defaults[key] = value
    # A long result (one row per time and label) is fetched as a table and split
    # into one series per label in Grafana. Asking the data source for a time
    # series instead fails with "can not convert to wide series" when the range
    # has no rows (Grafana 13.3.2 on the Pi), instead of showing "No data".
    panel = {'type': 'timeseries', 'title': title, 'description': description,
             'targets': [target(query, table=bool(long_by))],
             'fieldConfig': {'defaults': defaults, 'overrides': overrides or []},
             'options': {'legend': {'displayMode': 'list', 'placement': 'bottom', 'showLegend': True},
                         'tooltip': {'mode': 'multi', 'sort': 'desc'}}}
    if time_from:
        panel['timeFrom'] = time_from
    if long_by:
        panel['transformations'] = [{'id': 'prepareTimeSeries', 'options': {'format': 'multi'}}]
    return panel


def table(title: str, query: str, *, description: str, overrides: list, time_from: str | None = None) -> dict:
    panel = {'type': 'table', 'title': title, 'description': description, 'targets': [target(query, table=True)],
             'fieldConfig': {'defaults': {'noValue': 'No data', 'custom': {'align': 'auto'}}, 'overrides': overrides},
             'options': {'showHeader': True, 'cellHeight': 'sm'}}
    if time_from:
        panel['timeFrom'] = time_from
    return panel


def stat(title: str, query: str, *, description: str, unit: str = 'none') -> dict:
    return {'type': 'stat', 'title': title, 'description': description, 'targets': [target(query, table=True)],
            'fieldConfig': {'defaults': {'unit': unit, 'noValue': 'No data', 'color': {'mode': 'fixed', 'fixedColor': 'text'}},
                            'overrides': []},
            'options': {'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False},
                        'colorMode': 'none', 'graphMode': 'none', 'textMode': 'value'}}


AGE = {'unit': 's', 'custom.cellOptions': {'type': 'color-text'},
       'thresholds': steps((None, 'green'), (STALE_S, 'red'))}
STATUS_COLORS = {'healthy': 'green', 'degraded': 'yellow', 'failed': 'red', 'online': 'green', 'offline': 'red'}
STATUS = {'mappings': mapping(STATUS_COLORS), 'custom.cellOptions': {'type': 'color-text'}}
GAP_NOTE = 'A break in the line is missing data (sensor failure or station stopped), never a zero.'


def note(markdown: str) -> dict:
    """Explanation shown at the top of a dashboard: what it shows and how to read it."""
    return {'type': 'text', 'title': '', 'transparent': True,
            'options': {'mode': 'markdown', 'content': markdown.strip()}}


# --- Panels, defined once: the overview reuses some of them ---------------------------

def latest_readings() -> dict:
    return table('Latest readings', 'latest_readings',
                 description=('Last environment event received, whatever the selected range. Each channel with its '
                              f'stored unit and quality. Age above {STALE_S} s means the sensors are not reporting.'),
                 overrides=[override('age_seconds', **AGE, displayName='Age'),
                            override('time', unit='dateTimeAsIso', displayName='Observed at'),
                            override('quality', mappings=mapping({'ok': 'green', 'unavailable': 'orange', 'error': 'red'}),
                                     **{'custom.cellOptions': {'type': 'color-text'}})])


def detections_total() -> dict:
    return stat('Detections in range', 'detections_total',
                description='Stored detection events in the selected range. Observations, not individual birds.')


def species_total() -> dict:
    return stat('Species in range', 'species_total', description='Different scientific names among those detections.')


def latest_detections() -> dict:
    return table('Latest detections', 'latest_detections',
                 description=('Most recent 200 detection events of the range. Score is the model output, not a '
                              'probability. The event_id used to trace an event is hidden; inspect the panel data.'),
                 overrides=[override('time', unit='dateTimeAsIso', displayName='Observed at'),
                            override('bird', displayName='Bird'),
                            override('species', displayName='Scientific name'),
                            override('confidence', unit='percentunit', decimals=0, displayName='Score'),
                            override('event_id', **{'custom.hidden': True})])


def service_status() -> dict:
    return table('Services: declared status and last update', 'service_status',
                 description=('Status of each service in the last health event and when that event was produced. '
                              f'The message is retained: above {STALE_S} s the status is stale and must not be trusted.'),
                 overrides=[override('status', **STATUS), override('age_seconds', **AGE, displayName='Age'),
                            override('last_update', unit='dateTimeAsIso', displayName='Last update')])


# --- The five dashboards ---------------------------------------------------------------

def overview(grid: Layout) -> None:
    grid.add(note(f"""
**What the station sees right now.** Latest sensor readings, birds detected in the selected range and the state
of each service. Open a section with the buttons above for the detail; they keep the time range.
Times are shown in Europe/Madrid. Everything comes from the station's own database, read-only.
An **Age** in red (over {STALE_S} s) means that part of the station has stopped reporting.
"""), 24, 3)
    grid.add(detections_total(), 4, 8)
    grid.add(species_total(), 4, 8)
    grid.add(latest_detections(), 16, 8)
    grid.add(latest_readings(), 12, 7)
    grid.add(service_status(), 12, 7)
    grid.add(series('Temperature', 'temperature', unit='celsius', name='Temperature', decimals=1,
                    description='BME280 air temperature in °C. ' + GAP_NOTE), 24, 7)


def environment(grid: Layout) -> None:
    grid.add(note("""
**Environment.** BME280 temperature, humidity and absolute pressure, and the Grove light sensor, every 30 s.
**A break in a line is missing data** (sensor failure or station stopped), never a zero.
Light is in **raw** units 0–1000, not lux: there is no validated conversion. The table gives the unit and quality of each channel.
"""), 24, 3)
    grid.add(latest_readings(), 24, 6)
    grid.add(series('Temperature', 'temperature', unit='celsius', name='Temperature', decimals=1,
                    description='BME280 air temperature in °C. ' + GAP_NOTE), 12, 8)
    grid.add(series('Relative humidity', 'humidity', unit='percent', name='Humidity', decimals=1,
                    minimum=0, maximum=100, description='BME280 relative humidity in %. ' + GAP_NOTE), 12, 8)
    grid.add(series('Pressure', 'pressure', unit='pressurehpa', name='Pressure', decimals=1,
                    description='BME280 absolute pressure in hPa (not reduced to sea level). ' + GAP_NOTE), 12, 8)
    grid.add(series('Light (raw)', 'light_raw', unit='suffix: raw', name='Light', decimals=0, minimum=0, maximum=1000,
                    description=('Grove light sensor, raw 0..1000 per mille of the supply. It is NOT lux: there is no '
                                 'validated conversion. ') + GAP_NOTE), 12, 8)


def birds(grid: Layout) -> None:
    grid.add(note("""
**Birds.** BirdNET detections stored by the station. Each detection is one 3-second window in which the model
recognised a species: an **observation, not an individual bird**. Counts are exactly what the database holds for the
selected range. An hour without a bar means nothing was stored; it does not prove there were no birds.
"""), 24, 3)
    grid.add(detections_total(), 4, 8)
    grid.add(species_total(), 4, 8)
    grid.add(series('Detections per hour by species', 'detections_per_hour', unit='none',
                    name='${__field.labels.species}', bars=True, decimals=0, long_by='species', stacked=True,
                    minimum=0, description=('Detection events per UTC hour, one series per species. An hour without a '
                                            'bar had no detection stored; that alone does not mean no birds, the '
                                            'station may not have been listening.')), 16, 8)
    grid.add(table('Detections by species', 'detections_by_species',
                   description=('Count per species in the selected range. It is the same count the database holds: '
                                'SELECT count(*) FROM detections for that range. Confidence is a model score.'),
                   overrides=[override('last_detected', unit='dateTimeAsIso', displayName='Last detected'),
                              override('bird', displayName='Bird'),
                              override('species', displayName='Scientific name'),
                              override('max_confidence', unit='percentunit', decimals=0,
                                       displayName='Best score')]), 12, 9)
    grid.add(latest_detections(), 12, 9)


def health(grid: Layout) -> None:
    grid.add(note(f"""
**Station health.** The Raspberry Pi and its services, reported by the health monitor every 30 s.
**Age** is how old the last report is: over {STALE_S} s it is stale and must not be trusted, whatever status it shows.
MQTT availability is each service announcing itself online or going offline. Red lines are the resource budgets of ADR 0001.
"""), 24, 3)
    grid.add(service_status(), 12, 7)
    grid.add(table('MQTT availability: last transition', 'mqtt_availability',
                   description=('Last online/offline message of each service. An offline from a Last Will carries the '
                                'connection time, so the reception time is shown.'),
                   overrides=[override('status', **STATUS),
                              override('last_update', unit='dateTimeAsIso', displayName='Last update')]), 12, 7)
    grid.add(series('CPU', 'cpu_percent', unit='percent', name='CPU', decimals=0, minimum=0, maximum=100,
                    thresholds=steps((None, 'green'), (90, 'red')),
                    description='Whole-device CPU averaged over each 30 s interval. Budget line at 90 %.'), 12, 7)
    grid.add(series('SoC temperature', 'cpu_temperature_c', unit='celsius', name='SoC', decimals=1,
                    thresholds=steps((None, 'green'), (80, 'red')),
                    description='Raspberry Pi SoC temperature. Budget line at 80 °C (ADR 0001).'), 12, 7)
    grid.add(series('Memory used', 'memory_used_bytes', unit='bytes', name='Used', minimum=0,
                    thresholds=steps((None, 'green'), (3 * 1024**3, 'red')),
                    description='MemTotal - MemAvailable. Budget line at 3 GiB of 4 GiB.'), 12, 7)
    grid.add(series('Disk free', 'disk_free_bytes', unit='bytes', name='Free', minimum=0,
                    thresholds=steps((None, 'red'), (1024**3, 'green')),
                    description='Free space where the database lives. Below 1 GiB the station is in degraded mode (ADR 0007).'), 12, 7)


def trends(grid: Layout) -> None:
    grid.add(note("""
**Daily trends.** One value per local day (Europe/Madrid), always the **last 30 days** whatever range is selected;
today is updated every minute. **A missing day had no data at all.** A day with data but no detections shows 0 in the
coverage table. Coverage says the station was running, not that it was listening: do not use it to compute bird rates.
"""), 24, 3)
    grid.add(series('Detections per day', 'daily_detections', unit='none', name='Detections', bars=True, decimals=0,
                    minimum=0, time_from='30d',
                    description=('Last 30 days regardless of the selected range. A day without a bar has NO DATA (the '
                                 'station stored nothing). A day with data and zero detections is in the coverage '
                                 'table with 0.')), 12, 8)
    grid.add(series('Daily temperature', 'daily_temperature', unit='celsius', name='', decimals=1, time_from='30d',
                    daily=True,
                    description='Minimum, mean and maximum of the valid readings of each local day. Last 30 days.'), 12, 8)
    grid.add(table('Daily coverage', 'daily_coverage', time_from='30d',
                 description=('One row per local day WITH data; absent days had no event at all. Telemetry coverage is '
                              'the share of minutes with any station event: it shows the station was alive, not that '
                              'it was listening. Do not use it to compute bird rates.'),
                 overrides=[override('telemetry_coverage', unit='percent', displayName='Telemetry coverage'),
                            override('minutes_with_data', displayName='Minutes with data'),
                            override('minutes_in_day', displayName='Minutes in day')]), 24, 8)


#: file name, uid, title, short description, builder. The number in the title
#: orders the buttons, which Grafana sorts by title.
SECTIONS = [
    ('txori.json', 'txori-kantua', '1 · Overview',
     'What the station sees right now: latest readings, birds and service state.', overview),
    ('txori-environment.json', 'txori-environment', '2 · Environment',
     'Temperature, humidity, pressure and light over time.', environment),
    ('txori-birds.json', 'txori-birds', '3 · Birds',
     'BirdNET detections: per hour, per species and the latest ones.', birds),
    ('txori-health.json', 'txori-health', '4 · Station health',
     'Services, MQTT availability, CPU, temperature, memory and disk.', health),
    ('txori-trends.json', 'txori-trends', '5 · Daily trends',
     'One value per local day over the last 30 days, with coverage.', trends),
]

#: The buttons at the top of every dashboard: one per dashboard with the tag,
#: keeping the selected time range, so the five behave like tabs.
NAVIGATION = [{'title': 'Sections', 'type': 'dashboards', 'tags': [TAG], 'asDropdown': False,
               'includeVars': False, 'keepTime': True, 'targetBlank': False, 'icon': 'external link'}]


def build(uid: str = 'txori-kantua') -> dict:
    """One dashboard of the set, by uid (the overview by default)."""
    _file, uid, title, description, fill = next(section for section in SECTIONS if section[1] == uid)
    grid = Layout()
    fill(grid)
    return {
        'uid': uid, 'title': title, 'tags': [TAG],
        'description': description + ' Read from SQLite (ADR 0004).',
        'schemaVersion': 39, 'version': 3, 'editable': False, 'graphTooltip': 1,
        'timezone': 'Europe/Madrid', 'refresh': '10s', 'time': {'from': 'now-6h', 'to': 'now'},
        'timepicker': {'refresh_intervals': ['10s', '30s', '1m', '5m', '15m']},
        'templating': {'list': []}, 'annotations': {'list': []}, 'links': NAVIGATION,
        'panels': grid.panels,
    }


def build_all() -> dict[Path, dict]:
    return {DASHBOARDS / name: build(uid) for name, uid, *_ in SECTIONS}


def queries_sql() -> str:
    out = ['-- Queries of the dashboards/txori*.json dashboards. Generated by tools/build_dashboard.py: edit that file.',
           '-- $__from and $__to are the dashboard range in Unix milliseconds; time columns are Unix seconds.',
           '-- Grafana opens the database read-only (ADR 0004).', '']
    for name, query in SQL.items():
        out.append(f'-- {name}')
        if name in NOTES:
            out.append(f'-- {NOTES[name]}')
        out += [query + ';', '']
    return '\n'.join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true', help='do not write; fail if the committed files differ')
    args = parser.parse_args(argv)
    wanted = {path: json.dumps(dashboard, indent=2, ensure_ascii=False) + '\n'
              for path, dashboard in build_all().items()}
    wanted[QUERIES] = queries_sql()
    stale = [path for path, text in wanted.items() if not path.exists() or path.read_text(encoding='utf-8') != text]
    if args.check:
        for path in stale:
            print(f'out of date: {path.relative_to(ROOT)} (run python tools/build_dashboard.py)', file=sys.stderr)
        return 1 if stale else 0
    for path in stale:
        path.write_text(wanted[path], encoding='utf-8')
        print(f'wrote {path.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
