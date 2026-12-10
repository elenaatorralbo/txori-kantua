"""Generate the seasonal species allowlist of the station (issue #17).

BirdNET V2.4 ships a second model, ``meta-model.tflite``: given a latitude, a
longitude and a week of the year (48 weeks, four per month), it returns for
each of the 6 522 classes how likely the species is to occur there and then
(trained on eBird data). BirdNET-Analyzer uses it as its location filter with
a cut-off of 0.03. This command runs it **once, offline**, for one coarse grid
cell and writes a JSON configuration that is reviewed and committed::

    python -m txori_kantua.audio.species_list --model-dir DIR \\
        --region bizkaia --lat 43.26 --lon -2.93 > src/txori_kantua/audio/filters/bizkaia.json

Privacy: the coordinates are rounded to a ``--grid`` cell (0.5° by default,
about 55 × 40 km here) **before** they are used or written. Only the cell
centre appears in the file; the station's position is never stored, and no
location ever reaches an event (the detection contract forbids it).

A month's allowlist is the union of its four weeks: a species is allowed in
May if it occurs in any week of May. The global confidence threshold and its
rationale come from ``--threshold`` / ``--threshold-rationale``; per-species
thresholds are added by hand to the file, each with a written reason.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from .birdnet import DEFAULT_MODEL_DIR, PRECISIONS, file_sha256, find_model, load_interpreter, load_labels
from .filtering import CONFIG_VERSION

#: BirdNET-Analyzer's default location filter cut-off (``--sf_thresh``).
OCCURRENCE_THRESHOLD = 0.03
WEEKS_PER_MONTH = 4
DEFAULT_GRID = 0.5

DEFAULT_THRESHOLD_RATIONALE = (
    "0.6: lowest threshold that meets the quality criterion of ADR 0008 on the labelled corpus "
    "of #25 (221 bird windows of 16 species, 70 negative windows): precision 97.5 % (116/119), "
    "0/70 false alarms on negatives, 15/17 recordings found; at 0.5 generated white noise gave "
    "3/70 false alarms (Dryobates minor, 0.51-0.57). See docs/recognition-quality.md. A score i"
    "s not a probability. Re-measure with the station's microphone noise on the Pi."
)


def snap(value: float, grid: float) -> float:
    """Centre of the grid cell, so only the cell is ever stored."""
    return round(round(value / grid) * grid, 4)


def weeks_of(month: int) -> range:
    """BirdNET's weeks (1–48) that belong to a month (1–12)."""
    first = (month - 1) * WEEKS_PER_MONTH + 1
    return range(first, first + WEEKS_PER_MONTH)


class MetaModel:
    """BirdNET's location/season model: (lat, lon, week) → occurrence per class."""

    def __init__(self, path: Path | str, interpreter: Any | None = None) -> None:
        self.path = Path(path)
        if interpreter is None:
            interpreter, *_ = load_interpreter(self.path)
        interpreter.allocate_tensors()
        (inp,) = interpreter.get_input_details()
        (out,) = interpreter.get_output_details()
        if list(inp["shape"]) != [1, 3]:
            raise ValueError(f"unexpected meta-model input {list(inp['shape'])}")
        self._interpreter, self._input, self._output = interpreter, inp["index"], out["index"]
        self.outputs = int(out["shape"][-1])

    def occurrence(self, lat: float, lon: float, week: int) -> np.ndarray:
        if not -90 <= lat <= 90 or not -180 <= lon <= 180 or not (week == -1 or 1 <= week <= 48):
            raise ValueError("latitude, longitude or week out of range")
        sample = np.array([[lat, lon, week]], dtype=np.float32)
        self._interpreter.set_tensor(self._input, sample)
        self._interpreter.invoke()
        return np.array(self._interpreter.get_tensor(self._output)[0], dtype=np.float32)


def monthly_allowlists(meta: MetaModel, labels: Sequence[Any], lat: float, lon: float, *,
                       occurrence_threshold: float = OCCURRENCE_THRESHOLD) -> dict[str, list[str]]:
    """``{"1": [...], …, "12": [...]}``: species likely in any week of each month."""
    if meta.outputs != len(labels):
        raise ValueError(f"meta-model has {meta.outputs} outputs but {len(labels)} labels")
    months = {}
    for month in range(1, 13):
        present: set[str] = set()
        for week in weeks_of(month):
            scores = meta.occurrence(lat, lon, week)
            present.update(labels[i].scientific_name for i in np.flatnonzero(scores >= occurrence_threshold)
                           if labels[i].is_species)
        months[str(month)] = sorted(present)
    return months


def build_config(meta: MetaModel, labels: Sequence[Any], *, region: str, lat: float, lon: float,
                 grid: float = DEFAULT_GRID, threshold: float = 0.6,
                 threshold_rationale: str = DEFAULT_THRESHOLD_RATIONALE,
                 occurrence_threshold: float = OCCURRENCE_THRESHOLD, candidate_floor: float = 0.1,
                 meta_sha256: str | None = None, today: date | None = None) -> dict[str, Any]:
    if not region or not region.replace("-", "").isalnum() or region != region.lower():
        raise ValueError("region must be a lowercase name such as 'bizkaia'")
    if not 0 < grid <= 5:
        raise ValueError("grid must be in (0, 5] degrees")
    if not math.isfinite(threshold) or not candidate_floor <= threshold <= 1:
        raise ValueError("threshold must be in [candidate_floor, 1]")
    cell_lat, cell_lon = snap(lat, grid), snap(lon, grid)
    seasons = monthly_allowlists(meta, labels, cell_lat, cell_lon, occurrence_threshold=occurrence_threshold)
    today = today or date.today()
    return {
        "version": CONFIG_VERSION,
        "revision": f"{region}-{today.isoformat()}",
        "region": region,
        "threshold": threshold,
        "threshold_rationale": threshold_rationale,
        "candidate_floor": candidate_floor,
        "species_thresholds": {},
        "location": {
            "grid_degrees": grid,
            "cell_centre": [cell_lat, cell_lon],
            "note": "Centre of a coarse grid cell; the station's own position is not stored.",
        },
        "source": {
            "model": "BirdNET V2.4 meta-model (location and season), https://doi.org/10.5281/zenodo.15050749",
            "licence": "CC BY-NC 4.0",
            "meta_model_sha256": meta_sha256,
            "occurrence_threshold": occurrence_threshold,
            "weeks_per_month": WEEKS_PER_MONTH,
            "generated_by": "python -m txori_kantua.audio.species_list",
            "generated_on": today.isoformat(),
        },
        "seasons": {region: seasons},
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m txori_kantua.audio.species_list",
                                description=__doc__.split("\n\n")[0])
    p.add_argument("--model-dir", default=str(DEFAULT_MODEL_DIR))
    p.add_argument("--precision", choices=PRECISIONS, default="fp32",
                   help="which archive's meta-model and labels to use (they are identical)")
    p.add_argument("--region", required=True, help="lowercase name of the area, e.g. bizkaia")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--grid", type=float, default=DEFAULT_GRID, help="cell size in degrees")
    p.add_argument("--threshold", type=float, default=0.6, help="global confidence threshold (#25)")
    p.add_argument("--threshold-rationale", default=DEFAULT_THRESHOLD_RATIONALE)
    p.add_argument("--occurrence-threshold", type=float, default=OCCURRENCE_THRESHOLD)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    model_path, labels_path = find_model(args.model_dir, args.precision)
    meta_path = model_path.with_name("meta-model.tflite")
    if not meta_path.is_file():
        print(f"meta-model not found: {meta_path}", file=sys.stderr)
        return 1
    config = build_config(MetaModel(meta_path), load_labels(labels_path), region=args.region,
                          lat=args.lat, lon=args.lon, grid=args.grid, threshold=args.threshold,
                          threshold_rationale=args.threshold_rationale,
                          occurrence_threshold=args.occurrence_threshold,
                          meta_sha256=file_sha256(meta_path))
    print(json.dumps(config, indent=1, ensure_ascii=False))
    sizes = [len(v) for v in config["seasons"][args.region].values()]
    print(f"{args.region}: cell {config['location']['cell_centre']}, {min(sizes)}–{max(sizes)} "
          "species per month", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
