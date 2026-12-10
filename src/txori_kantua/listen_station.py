"""Button-controlled listening with status messages on the Grove 16x2 LCD.

A short press of the Grove button starts or stops the inference service
(microphone -> BirdNET -> MQTT). The LCD shows whether the station is
listening and the latest detection received over MQTT, with its score and age.

Runs as the station unit (systemd notify + watchdog). Starting and stopping
txori-inference.service needs a polkit rule for the service user.
"""
import argparse
import json
import logging
import os
import signal
import subprocess
import threading
import time
from importlib.resources import files

from .lcd import normalize_text
from .messaging.client import MqttConnection, MqttSettings
from .messaging.timestamps import to_epoch_ms

LOG = logging.getLogger(__name__)
COLS = 16
INFERENCE_UNIT = 'txori-inference.service'


def notify(message):
    address = os.environ.get('NOTIFY_SOCKET')
    if not address:
        return
    import socket
    if address.startswith('@'):
        address = '\0' + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.sendto(message.encode(), address)


def fit(text):
    return normalize_text(text)[:COLS].ljust(COLS)


def marquee(text, step):
    """Scroll text longer than the LCD width, one character per step."""
    text = normalize_text(text)
    if len(text) <= COLS:
        return text
    loop = text + '   '
    start = step % len(loop)
    return (loop + loop)[start:start + COLS]


def age_text(seconds):
    if seconds < 60:
        return f'{int(seconds)}s ago'
    return f'{int(seconds // 60)}min ago'


class Listening:
    """Start, stop and query the inference unit through systemctl."""

    def __init__(self, unit=INFERENCE_UNIT, run=subprocess.run):
        self.unit, self._run = unit, run

    def state(self):
        result = self._run(['systemctl', 'is-active', self.unit],
                           capture_output=True, text=True, timeout=5)
        return result.stdout.strip() or 'unknown'

    def set(self, on):
        verb = 'start' if on else 'stop'
        result = self._run(['systemctl', '--no-block', verb, self.unit],
                           capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            LOG.error('systemctl %s failed: %s', verb, result.stderr.strip())
            return False
        LOG.info('listening %s requested', 'on' if on else 'off')
        return True


class Button:
    """Debounced press detector on one GPIO line (Grove button: high = pressed)."""

    def __init__(self, chip, pin, active=1, debounce_s=0.05, driver=None):
        if driver is None:
            import lgpio as driver
        self.driver, self.pin, self.active, self.debounce_s = driver, pin, active, debounce_s
        self.handle = driver.gpiochip_open(chip)
        try:
            driver.gpio_claim_input(self.handle, pin)
        except BaseException:
            driver.gpiochip_close(self.handle)
            raise
        self._stable = False
        self._candidate, self._since = False, 0.0

    def pressed(self, now):
        """True once per press (on the debounced rising edge)."""
        try:
            level = self.driver.gpio_read(self.handle, self.pin) == self.active
        except Exception:
            return False
        if level != self._candidate:
            LOG.info('button GPIO%d level %s', self.pin, 'pressed' if level else 'released')
            self._candidate, self._since = level, now
            return False
        if level != self._stable and now - self._since >= self.debounce_s:
            self._stable = level
            return level
        return False

    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            self.driver.gpiochip_close(handle)


class Lcd:
    """Grove JHD1802 16x2; writes only the rows that changed."""

    def __init__(self):
        from grove.display.jhd1802 import JHD1802
        self.dev = JHD1802()
        self.rows = [None, None]

    def show(self, top, bottom):
        for index, text in enumerate((top, bottom)):
            text = fit(text)
            if text != self.rows[index]:
                self.dev.setCursor(index, 0)
                self.dev.write(text)
                self.rows[index] = text

    def close(self):
        try:
            self.dev.clear()
        except Exception:
            LOG.exception('LCD clear failed')


class Detections:
    """Latest detection for this station, fed from the MQTT thread."""

    def __init__(self, catalogue, language='en'):
        self.catalogue, self.language = catalogue, language
        self._lock = threading.Lock()
        self.latest = None   # (observed_epoch_s, name, confidence)
        self.count = 0

    def receive(self, kind, event, topic):
        name = event['species']['scientific_name']
        common = self.catalogue.get(name, {}).get(self.language) or name
        observed = to_epoch_ms(event['observed_at']) / 1000
        with self._lock:
            self.count += 1
            if self.latest is None or observed >= self.latest[0]:
                self.latest = (observed, common, float(event['confidence']))
        LOG.info('detection %s %.2f', name, event['confidence'])

    def snapshot(self):
        with self._lock:
            return self.latest, self.count


def frame(state, pending, connected, detections, now, step, show_for):
    """Return the two LCD rows for the current situation."""
    latest, count = detections.snapshot()
    if pending == 'on' and state != 'active':
        return 'Starting...', 'loading model'
    if pending == 'off' and state not in ('inactive', 'failed'):
        return 'Stopping...', ''
    if state == 'failed':
        return 'Listen error', 'Press to retry'
    if state != 'active':
        return 'Txori Kantua', 'Press to listen'
    if not connected:
        return 'Listening' + '.' * (step % 4), 'No MQTT'
    if latest is not None and 0 <= now - latest[0] <= show_for:
        _, name, confidence = latest
        return marquee(name, step), f'{confidence * 100:.0f}% {age_text(now - latest[0])}'
    bottom = f'Detections: {count}' if count else 'Press to stop'
    return 'Listening' + '.' * (step % 4), bottom


def load_catalogue():
    with files('txori_kantua').joinpath('bird_names.json').open(encoding='utf-8') as stream:
        return json.load(stream)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chip', type=int, default=0)
    parser.add_argument('--button-pin', type=int, required=True, help='BCM GPIO of the Grove button')
    parser.add_argument('--button-active', type=int, choices=(0, 1), default=1)
    parser.add_argument('--language', choices=('es', 'eu', 'en'), default='en')
    parser.add_argument('--show-seconds', type=int, default=60,
                        help='how long a detection stays on the LCD')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    lcd = Lcd()
    lcd.show('Txori Kantua', 'Booting...')
    button = Button(args.chip, args.button_pin, args.button_active)
    listening = Listening()
    detections = Detections(load_catalogue(), args.language)
    mqtt = MqttConnection(MqttSettings.from_env(service='station'))
    mqtt.subscribe('detection', detections.receive)
    mqtt.start()
    notify('READY=1')

    state, pending, pending_since = listening.state(), None, 0.0
    last_poll = last_step = 0.0
    step = 0
    try:
        while not stop.is_set():
            now = time.monotonic()
            if button.pressed(now) and pending is None:
                want = state not in ('active', 'activating')
                if listening.set(want):
                    pending, pending_since = ('on' if want else 'off'), now
            if now - last_poll >= 1.0:
                state, last_poll = listening.state(), now
                done = (pending == 'on' and state in ('active', 'failed')) or \
                       (pending == 'off' and state in ('inactive', 'failed'))
                if done or (pending and now - pending_since > 120):
                    pending = None
            if now - last_step >= 0.5:
                step, last_step = step + 1, now
                lcd.show(*frame(state, pending, mqtt.connected, detections,
                                time.time(), step, args.show_seconds))
                notify('WATCHDOG=1')
            stop.wait(0.02)
    finally:
        for action in (mqtt.close, button.close, lcd.close):
            try:
                action()
            except Exception:
                LOG.exception('cleanup failed')


if __name__ == '__main__':
    main()
