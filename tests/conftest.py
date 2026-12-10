"""Suite-wide rules for markers (issue #27).

``hardware`` tests touch the real station: the USB microphone, the I2C bus,
GPIO, the installed models and the system configuration. CI deselects them
(``-m 'not hardware ...'``). If someone runs them by hand off the Pi, they are
skipped with the reason instead of failing on a missing device, so a skip is
never mistaken for a pass: the report says why. The procedure to run them on
the Pi is in docs/testing.md.
"""

from pathlib import Path

import pytest

MODEL_FILE = Path("/proc/device-tree/model")


def raspberry_pi_model(path: Path = MODEL_FILE) -> str | None:
    try:
        model = path.read_bytes().rstrip(b"\0").decode("ascii", "replace")
    except OSError:
        return None
    return model if model.startswith("Raspberry Pi") else None


def pytest_collection_modifyitems(config, items):
    model = raspberry_pi_model()
    if model is not None:
        return
    skip = pytest.mark.skip(reason="hardware test: needs the Raspberry Pi station (docs/testing.md)")
    for item in items:
        if "hardware" in item.keywords:
            item.add_marker(skip)
