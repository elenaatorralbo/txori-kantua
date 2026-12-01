# Daily aggregates (issue #28)

`txori_kantua.aggregates.daily_summaries` turns stored contract events into
the `DailySummary` items of `GET /api/v1/summaries/daily`
([OpenAPI](../contracts/openapi.yaml)). It is a pure function: the API of
[#20](https://github.com/elenaatorralbo/txori-kantua/issues/20) calls it, and
the dashboards of [#21](https://github.com/elenaatorralbo/txori-kantua/issues/21)
read its saved result instead of reproducing the rules in SQL. The
`daily_summaries` table of ADR 0003 is a projection that can be rebuilt from
the base tables.

## Projection for the dashboard

SQLite has no time zones, so a SQL copy of the local-day rule would be wrong on
the clock-change days. Instead ingest keeps the `daily_summaries` table up to
date with the output of this function, and Grafana reads that table:

- Every minute, after retention maintenance, ingest calls
  `Store.refresh_projections()`: it rewrites the summary of the current local
  day and saves the past days that have events but no saved row, newest
  first, **at most two days per minute**.
- The current local day is **rewritten every minute**, so its row always
  exists while it has events and the dashboard count equals the stored count
  with at most one minute of delay. Storing an event of the current day does
  not drop the row: on the Pi (1/12/2026) dropping it with each 30-second
  health event left the dashboards without a row for today almost all the
  time.
- A late event of a **past** day drops that day's row, so it is never shown
  with old counts, and it is rebuilt. Older days without a row (data from
  before this change, or a late event) are caught up one per minute.
- A day without events gets **no row**. A sealed day (already purged by
  retention) is never rebuilt.
- Cost: rebuilding a full day of 30-second telemetry (2,880 environment and
  2,880 health events plus 480 detections) took 28 ms on a development laptop.
  **Not measured on the Raspberry Pi.**

## Rules

| Rule | Why |
|---|---|
| A day is the **Europe/Madrid local day**; storage stays UTC; `start_utc`/`end_utc` are explicit | Clock-change days last 23 h (last Sunday of March) and 25 h (last Sunday of October) |
| Bucketing uses the UTC instant converted to local time, never the local clock text | The repeated 02:00–03:00 hour of October holds two different observations |
| Duplicates (same `event_id`) count once | QoS 1 can redeliver; ingest also deduplicates (#19) |
| Environmental statistics only over quality `ok` | A failed reading is a gap, not a 0 (environment contract) |
| A day with no station event is **not returned** | Missing day = no data |
| `detections_total: 0` with `coverage.minutes_with_data > 0` | No detections recorded; listening duration is unknown |
| `coverage.minutes_with_data / minutes_in_day` | Telemetry coverage only; not a denominator for bird rates |

## For the dashboard (#21)

- Read `daily_summaries.payload` with `json_extract`/`json_each`; use
  `start_utc` as the time of the day, not `day || 'T00:00:00Z'`.
- Show a day absent from the result as a gap ("no data"), not as a 0 bar.
- Show telemetry coverage next to counts and audio coverage as unknown.
  Never use telemetry minutes as the denominator of bird rates.
- Group by `date(observed_at, '+1 hour')` is **wrong** for half of the year:
  use the local day bounds, or let the API compute them.

## Limitation

Coverage counts minutes with any event of the station (detection,
environment, health). It shows that the station was alive, not that capture
and inference were running. `analyzed_audio_minutes` is null until completed
analyzed windows are measured, including windows without detections and gaps.
Availability/healthy status alone does not prove completed analysis.
Environmental coverage must use valid samples of the specific metric, not any
event. Mixed units within a day are rejected instead of silently averaged.
