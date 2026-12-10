"""Rules every systemd unit must follow (issue #29), checked without systemd.

That systemd accepts the units is checked by ``systemd-analyze verify`` inside
``deploy/systemd/install_services.sh`` on the Pi; that the flow survives two
reboots is checked by ``deploy/systemd/check_recovery.sh``.
"""
import re
import shutil
import subprocess
import tomllib
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UNITS = ROOT / 'deploy' / 'systemd'
INSTALLER = (UNITS / 'install_services.sh').read_text(encoding='utf-8')
SCRIPTS = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['scripts']
SERVICES = sorted(p.name for p in UNITS.glob('*.service'))
NEW_SERVICES = ['txori-ingest.service', 'txori-api.service', 'txori-sensors.service', 'txori-backup.service']
VENV_BIN = '/opt/txori-kantua/venv/bin/'


def parse(name):
    """Minimal parser that keeps repeated keys, as systemd allows."""
    sections = defaultdict(lambda: defaultdict(list))
    current = None
    text = (UNITS / name).read_text(encoding='utf-8').replace('\\\n', ' ')
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(('#', ';')):
            continue
        if line.startswith('[') and line.endswith(']'):
            current = line[1:-1]
            continue
        key, sep, value = line.partition('=')
        assert current and sep, f'{name}: unrecognised line {raw!r}'
        sections[current][key.strip()].append(value.strip())
    return sections


def one(unit, section, key):
    values = unit[section].get(key, [])
    assert len(values) == 1, f'expected one {section}.{key}, got {values}'
    return values[0]


# -- rules for every service, the team's included -----------------------------

@pytest.mark.parametrize('name', SERVICES)
def test_no_service_runs_as_root(name):
    user = one(parse(name), 'Service', 'User')
    assert user and user != 'root'


@pytest.mark.parametrize('name', SERVICES)
def test_hardening_and_no_core_dumps(name):
    unit = parse(name)
    assert one(unit, 'Service', 'LimitCORE') == '0'
    assert one(unit, 'Service', 'NoNewPrivileges') == 'yes'
    assert one(unit, 'Service', 'ProtectSystem') == 'strict'
    assert one(unit, 'Service', 'ProtectHome') == 'yes'


@pytest.mark.parametrize('name', SERVICES)
def test_kill_switch_stops_every_service(name):
    assert '!/boot/firmware/TXORI_DISABLED' in parse(name)['Unit']['ConditionPathExists']


# -- rules for the units of #29 --------------------------------------------------

@pytest.mark.parametrize('name', NEW_SERVICES)
def test_new_units_run_a_console_script_from_the_venv(name):
    command = one(parse(name), 'Service', 'ExecStart').split()
    assert command[0].startswith(VENV_BIN)
    assert command[0].removeprefix(VENV_BIN) in SCRIPTS


@pytest.mark.parametrize('name', NEW_SERVICES)
def test_new_units_use_the_unified_layout(name):
    unit = parse(name)
    assert one(unit, 'Service', 'User') == 'txori'
    assert one(unit, 'Service', 'WorkingDirectory') == '/opt/txori-kantua/app'
    assert all(not v.startswith('PYTHONPATH') for v in unit['Service'].get('Environment', []))


@pytest.mark.parametrize('name', NEW_SERVICES)
def test_secrets_only_through_environment_files(name):
    unit = parse(name)
    env = ' '.join(unit['Service'].get('Environment', [])).upper()
    assert 'PASSWORD' not in env and 'TOKEN' not in env
    for path in unit['Service'].get('EnvironmentFile', []):
        assert path.lstrip('-').startswith('/etc/txori-kantua/mqtt/')


@pytest.mark.parametrize('name', ['txori-ingest.service', 'txori-api.service', 'txori-backup.service'])
def test_only_the_data_directory_is_writable(name):
    assert parse(name)['Service'].get('ReadWritePaths') == ['/var/lib/txori-kantua']


@pytest.mark.parametrize('name', ['txori-ingest.service', 'txori-api.service', 'txori-sensors.service'])
def test_long_running_units_restart_bounded_memory_and_start_at_boot(name):
    unit = parse(name)
    assert one(unit, 'Service', 'Restart') == 'on-failure'
    assert 'MemoryMax' in unit['Service']
    assert one(unit, 'Install', 'WantedBy') == 'multi-user.target'
    assert one(unit, 'Service', 'IPAddressAllow') == 'localhost'


def test_ingest_depends_only_weakly_on_the_broker_and_waits_for_the_clock():
    unit = parse('txori-ingest.service')
    assert 'mosquitto.service' in ' '.join(unit['Unit']['Wants'])
    assert 'Requires' not in unit['Unit'] and 'BindsTo' not in unit['Unit']
    assert 'time-sync.target' in ' '.join(unit['Unit']['After'])
    assert one(unit, 'Service', 'EnvironmentFile') == '/etc/txori-kantua/mqtt/ingest.env'


def test_api_has_no_mqtt_credential_and_listens_on_loopback():
    unit = parse('txori-api.service')
    assert 'EnvironmentFile' not in unit['Service']
    assert 'TXORI_API_HOST=127.0.0.1' in unit['Service']['Environment']


def test_sensor_publisher_never_runs_with_the_legacy_station():
    # No static Conflicts=: with the listen-button drop-in txori-kantua.service
    # runs listen_station (LCD + button only) next to the publisher. The
    # installer disables the legacy station only when that drop-in is absent.
    unit = parse('txori-sensors.service')
    assert 'Conflicts' not in unit['Unit']
    assert one(unit, 'Service', 'DeviceAllow') == '/dev/i2c-1 rw'
    assert 'LISTEN_DROPIN="$UNIT_DIR/txori-kantua.service.d/20-listen-button.conf"' in INSTALLER
    legacy = INSTALLER.split('elif [ "$WITH_SENSORS" -eq 1 ]; then', 1)[1].split('\nfi\n', 1)[0]
    assert 'systemctl disable --now txori-kantua.timer' in legacy


def test_listen_station_drop_in_runs_the_listen_station():
    text = (UNITS / 'txori-kantua.service.d' / '20-listen-button.conf').read_text(encoding='utf-8')
    assert '-m txori_kantua.listen_station' in text
    assert 'txori_kantua.station ' not in text.replace('listen_station', '')


def test_database_path_is_the_same_everywhere():
    paths = set()
    for name in ['txori-ingest.service', 'txori-api.service', 'txori-backup.service']:
        paths |= {v for v in parse(name)['Service']['Environment'] if v.startswith('TXORI_DATABASE=')}
    assert paths == {'TXORI_DATABASE=/var/lib/txori-kantua/events.sqlite'}


def test_backup_is_daily_catches_up_and_keeps_seven():
    timer, service = parse('txori-backup.timer'), parse('txori-backup.service')
    assert one(timer, 'Timer', 'Unit') == 'txori-backup.service'
    assert one(timer, 'Timer', 'Persistent') == 'true'
    assert one(service, 'Service', 'Type') == 'oneshot'
    assert '--keep 7' in one(service, 'Service', 'ExecStart')
    assert 'Install' not in service, 'started by the timer, not at boot'


def test_health_monitor_watches_ingest_and_api():
    command = one(parse('txori-health.service'), 'Service', 'ExecStart')
    assert 'ingest=txori-ingest.service' in command and 'api=txori-api.service' in command


# -- installer and kill switch ---------------------------------------------------

@pytest.mark.parametrize('name', NEW_SERVICES + ['txori-backup.timer', 'txori-health.service', 'txori-inference.service'])
def test_installer_knows_every_unit_it_manages(name):
    assert name in INSTALLER


def test_installer_only_disables_the_legacy_station_on_request():
    block = INSTALLER.split('if [ "$WITH_SENSORS" -eq 1 ]; then\n  log "disabling', 1)
    assert len(block) == 2, 'the station is only touched inside the --with-sensors branch'
    assert INSTALLER.count('disable --now txori-kantua.timer') == 1


def test_safe_off_stops_the_new_units():
    text = (ROOT / 'deploy/provision/txori-safe-off').read_text(encoding='utf-8')
    for name in ['txori-ingest.service', 'txori-api.service', 'txori-sensors.service',
                 'txori-backup.timer', 'txori-health.service', 'txori-inference.service']:
        assert name in text


BASH = shutil.which('bash')


@pytest.mark.skipif(BASH is None, reason='requires bash')
@pytest.mark.parametrize('script', ['deploy/systemd/install_services.sh', 'deploy/systemd/check_recovery.sh',
                                    'deploy/provision/txori-safe-off'])
def test_script_syntax(script):
    result = subprocess.run([BASH, '-n', str(ROOT / script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
