"""Checks against the real station, run by hand on the Raspberry Pi (issue #27).

    python -m pytest -m hardware -rA tests/hardware      # procedure: docs/testing.md

Each test reads the device and stops: no audio is stored (the microphone test
keeps one window in RAM and reports its level only), nothing is written to the
I2C devices except the BME280 chip-id register read, and no service is
started or stopped. Off the Pi every test is skipped by ``tests/conftest.py``.

Environment variables, all optional:

* ``TXORI_AUDIO_DEVICE``: ALSA device; default the first USB capture card.
* ``TXORI_BIRDNET_MODEL_DIR`` / ``TXORI_BIRDNET_PRECISION``: installed models.
* ``TXORI_I2C_BUS``: default 1.
"""

import glob
import math
import os
from pathlib import Path

import pytest

from conftest import raspberry_pi_model

pytestmark = pytest.mark.hardware

LCD_ADDRESS = 0x3E  # JHD1802 text controller of the Grove 16x2 LCD


def test_running_on_a_raspberry_pi_5():
    model = raspberry_pi_model()
    assert model is not None and "Raspberry Pi 5" in model, model


def test_usb_microphone_delivers_a_window_in_ram():
    from txori_kantua.audio.capture import ArecordStream, window_stats
    from txori_kantua.audio.listener import auto_device, model_config

    config = model_config(os.environ.get("TXORI_AUDIO_DEVICE") or auto_device())
    with ArecordStream(config) as stream:
        buffer = stream.read_window()
        stats = window_stats(buffer, config)
        buffer[:] = bytes(len(buffer))  # only the level leaves this test
    assert math.isfinite(stats.rms_dbfs), "all-zero window: muted or disconnected input"
    assert not stats.clipping, f"clipping {stats.clipped_fraction:.3%}: lower the input gain"


def _bus():
    from txori_kantua.environment.i2c import open_bus

    return open_bus(int(os.environ.get("TXORI_I2C_BUS", "1")))


def _answers(bus, address):
    """True if a device acknowledges its address, like i2cdetect.

    A read is tried first. The Grove LCD text controller (JHD1802 at 0x3e) is
    write-only and NACKs reads (errno 121, seen on the Pi on 10/12/2026), so a
    zero-length write ("quick write") is tried next.
    """
    try:
        bus.read_byte(address)
        return True
    except OSError:
        pass
    try:
        bus.write_quick(address)
        return True
    except OSError:
        return False


def test_i2c_bus_has_bme280_base_hat_adc_and_lcd():
    from txori_kantua.environment.bme280 import ADDRESSES as BME_ADDRESSES
    from txori_kantua.environment.grove_adc import ADDRESSES as ADC_ADDRESSES

    bus = _bus()
    try:
        present = {address for address in (*BME_ADDRESSES, *ADC_ADDRESSES, LCD_ADDRESS) if _answers(bus, address)}
        bme = [a for a in BME_ADDRESSES if a in present]
        assert bme, "no BME280 at 0x76/0x77"
        assert bus.read_byte_data(bme[0], 0xD0) == 0x60, "device at the BME280 address is not a BME280"
        assert present & set(ADC_ADDRESSES), "no Grove Base Hat ADC at 0x08/0x04"
        assert LCD_ADDRESS in present, "no Grove LCD text controller at 0x3e"
    finally:
        bus.close()


def test_gpio_character_device_is_available():
    chips = glob.glob("/dev/gpiochip*")
    assert chips, "no /dev/gpiochip*: PIR and touch cannot be read"
    assert any(os.access(chip, os.R_OK | os.W_OK) for chip in chips), "user not in the gpio group"


@pytest.mark.model
def test_installed_birdnet_model_loads_and_scores_silence():
    import numpy as np

    from txori_kantua.audio.birdnet import DEFAULT_MODEL_DIR, BirdNet

    directory = os.environ.get("TXORI_BIRDNET_MODEL_DIR", str(DEFAULT_MODEL_DIR))
    precision = os.environ.get("TXORI_BIRDNET_PRECISION", "fp32")
    model = BirdNet.from_dir(directory, precision, num_threads=1)
    scores = model.predict(np.zeros(144_000, dtype=np.float32))
    assert scores.shape == (len(model.labels),) and float(scores.max()) < 0.5
    assert model.version().startswith(f"GLOBAL_6K_V2.4-{precision}+sha256.")


def test_privacy_configuration_keeps_audio_off_disk():
    from txori_kantua.privacy.system import Status, run_checks

    checks = {check.name: check for check in run_checks(Path("/"))}
    assert checks["Swap"].status is Status.PASS, checks["Swap"].observed
    assert checks["Core dump handler"].status is not Status.FAIL, checks["Core dump handler"].observed
