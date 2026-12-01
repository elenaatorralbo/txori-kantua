"""Health events are contract-valid, logged with event_id, and flag budgets."""

import io
import json
import logging

from txori_kantua.health import jsonlog
from txori_kantua.health.monitor import PENDING_EVENTS, Monitor, Thresholds, breaches, main, parse_services
from txori_kantua.health.services import ServiceWatcher
from txori_kantua.messaging import MqttConnection, validate
from txori_kantua.storage import Store

from support.fake_broker import FakeBroker, FakeClient


def watcher(*outputs):
    it = iter(outputs)
    return ServiceWatcher({"station": "txori-kantua.service"}, run=lambda cmd: next(it))


RUNNING = "LoadState=loaded\nActiveState=active\nSubState=running\nNRestarts=0\n"
STOPPED = "LoadState=loaded\nActiveState=inactive\nSubState=dead\nNRestarts=0\n"


def test_event_is_valid_even_when_metrics_are_missing(tmp_path, caplog):
    monitor = Monitor("station-01", watcher(STOPPED), proc=tmp_path, thermal=tmp_path / "none",
                      disk_path=str(tmp_path))
    with caplog.at_level(logging.INFO, logger="txori_kantua.health"):
        event = monitor.sample()
    validate("health", event)
    assert event["services"] == {"station": "failed"}
    assert event["cpu_percent"] is None and event["memory_used_bytes"] is None
    assert isinstance(event["disk_free_bytes"], int)
    record = caplog.records[0]
    assert record.levelno == logging.WARNING
    assert record.event_id == event["event_id"]
    assert record.systemd == "inactive/dead"


def test_status_change_logged_once(tmp_path, caplog):
    monitor = Monitor("station-01", watcher(RUNNING, RUNNING, STOPPED), proc=tmp_path, thermal=tmp_path / "x")
    with caplog.at_level(logging.INFO, logger="txori_kantua.health"):
        for _ in range(3):
            monitor.sample()
    assert [r.getMessage() for r in caplog.records] == ["service station is healthy", "service station is failed"]


def test_breaches_use_measured_budgets():
    limits = Thresholds()
    assert breaches({"cpu_temperature_c": 79.9, "disk_free_bytes": 5 * 1024**3}, limits) == []
    assert breaches({"cpu_temperature_c": 81.0}, limits) == ["cpu_temperature_c 81.0 >= 80.0"]
    assert breaches({"disk_free_bytes": 10, "cpu_percent": None}, limits) == ["disk_free_bytes 10 <= 1073741824"]


def test_json_log_line_carries_extra_fields_and_no_traceback():
    record = logging.LogRecord("txori_kantua.health", logging.WARNING, __file__, 1, "service %s is %s",
                               ("station", "failed"), None)
    record.event_id = "e1"
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        import sys
        record.exc_info = sys.exc_info()
    line = json.loads(jsonlog.JsonFormatter().format(record))
    assert line["msg"] == "service station is failed"
    assert line["event_id"] == "e1"
    assert line["level"] == "warning"
    assert line["error"] == "RuntimeError: boom"
    assert "Traceback" not in json.dumps(line)


def test_parse_services():
    assert parse_services(None) == {"station": "txori-kantua.service"}
    assert parse_services(["capture=txori-capture.service", "api=txori-api.service"]) == {
        "capture": "txori-capture.service", "api": "txori-api.service"}


def test_main_once_writes_one_valid_json_line(monkeypatch):
    monkeypatch.setattr("txori_kantua.health.monitor.time.sleep", lambda _s: None)
    out = io.StringIO()
    assert main(["--once"], watcher_factory=lambda units: watcher(STOPPED), out=out) == 0
    lines = out.getvalue().splitlines()
    assert len(lines) == 1
    validate("health", json.loads(lines[0]))


HEALTH_TOPIC = "txori/v1/station-01/health"


def fake_connection(broker):
    return lambda settings: MqttConnection(settings, client_factory=lambda s: FakeClient(broker, s.service))


def test_mqtt_publishes_the_same_event_retained_and_ingest_stores_it(monkeypatch, tmp_path):
    monkeypatch.setattr("txori_kantua.health.monitor.time.sleep", lambda _s: None)
    broker = FakeBroker()
    ingest = broker.connection("ingest")
    store = Store(tmp_path / "events.sqlite")
    ingest.subscribe("health", lambda kind, event, topic: store.insert(kind, event))
    out = io.StringIO()
    try:
        assert main(["--once", "--mqtt"], watcher_factory=lambda units: watcher(STOPPED), out=out,
                    connection_factory=fake_connection(broker)) == 0
        printed = json.loads(out.getvalue())
        assert [json.loads(p) for p in broker.published(HEALTH_TOPIC)] == [printed]
        assert json.loads(broker.retained[HEALTH_TOPIC]) == printed
        row = store.db.execute("SELECT event_id, payload FROM health_events").fetchone()
        assert row["event_id"] == printed["event_id"]
        assert json.loads(row["payload"])["services"] == {"station": "failed"}
        # The monitor announces itself and leaves as offline, like any service.
        assert len(broker.published("txori/v1/station-01/availability/monitor")) == 2
    finally:
        ingest.close()
        store.close()


def test_once_fails_when_the_broker_does_not_confirm(monkeypatch):
    monkeypatch.setattr("txori_kantua.health.monitor.time.sleep", lambda _s: None)
    broker = FakeBroker()
    broker.go_down()

    def offline(settings):
        connection = fake_connection(broker)(settings)
        connection.wait_connected = lambda timeout=None: False
        return connection

    out = io.StringIO()
    assert main(["--once", "--mqtt"], watcher_factory=lambda units: watcher(RUNNING), out=out,
                connection_factory=offline) == 1
    validate("health", json.loads(out.getvalue()))  # stdout still gets the event
    assert broker.published(HEALTH_TOPIC) == []


def test_broker_outage_keeps_a_bounded_queue_and_the_monitor_running(monkeypatch):
    broker = FakeBroker()
    broker.go_down()
    samples = iter(range(100))

    class Stop:
        def wait(self, seconds):
            return next(samples) >= PENDING_EVENTS + 5

    out = io.StringIO()
    connections = []

    def remember(settings):
        connections.append(fake_connection(broker)(settings))
        return connections[0]

    assert main(["--mqtt", "--interval", "30"], out=out, stop=Stop(),
                watcher_factory=lambda units: ServiceWatcher(units, run=lambda cmd: RUNNING),
                connection_factory=remember) == 0
    assert len(out.getvalue().splitlines()) == PENDING_EVENTS + 6
    assert connections[0].stats["published"] == PENDING_EVENTS
    assert connections[0].stats["rejected"] == 6


def test_mqtt_with_an_invalid_station_is_a_usage_error(capsys):
    assert main(["--mqtt", "--station-id", "Not Valid"], watcher_factory=lambda units: watcher(RUNNING)) == 2
    assert "invalid MQTT settings" in capsys.readouterr().err
