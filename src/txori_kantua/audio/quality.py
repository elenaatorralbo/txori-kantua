"""Recognition quality on a labelled, authorised corpus (issue #25).

Runs every window of ``quality_corpus.json`` (public bird recordings, public
recordings without birds or voices, and generated negatives) through the
station's own path (16-bit PCM window → :class:`Inference` → filter → v1
event), compares the events with the labels and writes a Markdown report::

    python -m txori_kantua.audio.quality --model-dir /opt/txori-kantua/models > report.md

Labels (see the manifest's ``label_policy``):

* a window of a bird recording carries the recording's foreground species.
  This is a **weak** label: the bird may be silent in some windows, so the
  window recall is a lower bound;
* every window of a negative recording, and of a generated negative, is
  labelled "no bird".

The report gives, with every denominator: window precision and recall per
species and overall, the confusion matrix (true label × top-1 prediction),
false alarms on negatives, recording-level detection, a threshold sweep with
and without the seasonal filter, the evaluation of the agreed quality
criterion, and the list of detections that disagree with the labels so that a
person can listen to the public recording at that second (``--review``).

Nothing here records or stores audio: the corpus files are public, verified by
SHA-256 and decoded in memory; only metadata goes into the report.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np

from . import corpus
from .birdnet import DEFAULT_MODEL_DIR, PRECISIONS, SAMPLE_RATE, WINDOW_SAMPLES, BirdNet
from .detect import to_pcm16
from .filtering import ConfidenceFilter, add_filter_arguments, load_filter_config
from .mic_check import header
from .pipeline import Inference, WindowPool
from ..messaging.timestamps import format_timestamp, parse_timestamp

MANIFEST = Path(__file__).with_name("quality_corpus.json")
NONE = "none"
#: Spring morning: every labelled species occurs in Bizkaia all year (filter).
DEFAULT_OBSERVED_AT = "2026-05-15T06:00:00.000Z"
THRESHOLDS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)


@dataclass(frozen=True)
class Criterion:
    """Quality criterion proposed in ADR 0008 (agreed in the Sprint 3 review)."""

    max_false_alarm_rate: float = 0.02   # negative windows with any bird event
    min_precision: float = 0.80          # window level, weak labels, before review
    min_recording_recall: float = 0.80   # bird recordings where their species is found


CRITERION = Criterion()


@dataclass(frozen=True)
class LabelledRecording:
    id: str
    kind: str                 # "bird" or "negative"
    label: str | None         # scientific name, or None for negatives
    file: str
    download_url: str
    page_url: str
    author: str
    license: str
    license_url: str
    sha256: str
    bytes: int
    notes: str = ""

    def path(self, cache: Path) -> Path:
        return cache / self.file

    @property
    def truth(self) -> str:
        return self.label or NONE


@dataclass(frozen=True)
class Synthetic:
    id: str
    generator: str
    windows: int
    seed: int = 0

    kind = "negative"
    label = None
    truth = NONE
    page_url = ""


def load_manifest(path: Path = MANIFEST) -> tuple[list[LabelledRecording], list[Synthetic], dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    fields = LabelledRecording.__dataclass_fields__
    recordings = [LabelledRecording(**{k: v for k, v in item.items() if k in fields}) for item in data["recordings"]]
    synthetic = [Synthetic(**item) for item in data.get("synthetic", [])]
    for rec in recordings:
        if rec.kind not in ("bird", "negative") or (rec.kind == "bird") != bool(rec.label):
            raise ValueError(f"{rec.id}: a bird recording needs a label and a negative must not have one")
    if len({r.id for r in [*recordings, *synthetic]}) != len(recordings) + len(synthetic):
        raise ValueError("duplicate ids in the quality corpus")
    return recordings, synthetic, data


def synthetic_windows(item: Synthetic) -> list[np.ndarray]:
    """Deterministic negatives: no bird can be in them by construction."""
    rng = np.random.default_rng(item.seed)
    t = np.arange(WINDOW_SAMPLES * item.windows, dtype=np.float64) / SAMPLE_RATE

    def scaled(x, dbfs):
        rms = float(np.sqrt(np.mean(x * x))) or 1.0
        return x / rms * 10 ** (dbfs / 20)

    if item.generator == "silence":
        x = np.zeros_like(t)
    elif item.generator == "white-noise":
        x = scaled(rng.standard_normal(t.size), -30)
    elif item.generator == "pink-noise":
        spectrum = np.fft.rfft(rng.standard_normal(t.size))
        spectrum /= np.sqrt(np.maximum(np.arange(spectrum.size), 1))
        x = scaled(np.fft.irfft(spectrum, t.size), -25)
    elif item.generator == "brown-noise":  # wind-like rumble
        x = np.cumsum(rng.standard_normal(t.size))
        x -= np.convolve(x, np.ones(4801) / 4801, mode="same")
        x = scaled(x, -20)
    elif item.generator == "mains-hum":
        x = scaled(sum(np.sin(2 * np.pi * 50 * k * t) / k for k in range(1, 6)), -20)
    elif item.generator == "tone-1khz":
        x = scaled(np.sin(2 * np.pi * 1000 * t), -20)
    else:
        raise ValueError(f"unknown generator {item.generator!r}")
    x = np.clip(x, -1, 1).astype(np.float32)
    return [x[i * WINDOW_SAMPLES:(i + 1) * WINDOW_SAMPLES] for i in range(item.windows)]


# ---------------------------------------------------------------------------
# Running the corpus
# ---------------------------------------------------------------------------

@dataclass
class WindowResult:
    source: Any                      # LabelledRecording or Synthetic
    index: int
    events: list[dict[str, Any]]

    @property
    def truth(self) -> str:
        return self.source.truth

    @property
    def offset_s(self) -> float:
        return 3.0 * self.index

    def predicted(self, threshold: float) -> dict[str, float]:
        best: dict[str, float] = {}
        for e in self.events:
            if e["confidence"] >= threshold:
                name = e["species"]["scientific_name"]
                best[name] = max(best.get(name, 0.0), e["confidence"])
        return best

    def top1(self, threshold: float) -> str:
        predicted = self.predicted(threshold)
        return max(predicted, key=lambda n: (predicted[n], n)) if predicted else NONE


def run(model, filter_, sources: Sequence[tuple[Any, Sequence[np.ndarray]]], *,
        observed_at: str = DEFAULT_OBSERVED_AT) -> tuple[list[WindowResult], Inference]:
    inference = Inference(model, filter_, "quality-eval")
    pool = WindowPool(1)
    base = parse_timestamp(observed_at)
    results = []
    for number, (source, pieces) in enumerate(sources):
        start = base + timedelta(hours=number)
        for index, piece in enumerate(pieces):
            window = pool.acquire()
            to_pcm16(np.array(piece, dtype=np.float32, copy=True), window.pcm)
            window.observed_at = format_timestamp(start + timedelta(seconds=3 * index))
            try:
                events = inference.process(window)
            except Exception:  # counted in inference.stats; the window yields nothing
                events = []
            results.append(WindowResult(source, index, events))
    return results, inference


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def ratio(part: int, whole: int) -> float:
    return part / whole if whole else math.nan


@dataclass
class Metrics:
    threshold: float
    bird_windows: int = 0
    negative_windows: int = 0
    true_positives: int = 0          # labelled species predicted in its window
    events: int = 0                  # (window, species) predictions
    false_positives: int = 0         # predictions of a species not labelled in that window
    reviewed_background: int = 0     # false positives a listener confirmed as real birds
    false_alarm_windows: int = 0     # negative windows with any prediction
    recordings: int = 0
    recordings_found: int = 0
    per_species: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))

    @property
    def precision(self) -> float:
        return ratio(self.true_positives, self.events)

    @property
    def precision_reviewed(self) -> float:
        return ratio(self.true_positives + self.reviewed_background, self.events)

    @property
    def recall(self) -> float:
        return ratio(self.true_positives, self.bird_windows)

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r and not math.isnan(p + r) else math.nan

    @property
    def false_alarm_rate(self) -> float:
        return ratio(self.false_alarm_windows, self.negative_windows)

    @property
    def recording_recall(self) -> float:
        return ratio(self.recordings_found, self.recordings)

    def meets(self, criterion: Criterion = CRITERION) -> dict[str, bool]:
        return {
            "false_alarm_rate": self.false_alarm_rate <= criterion.max_false_alarm_rate,
            "precision": self.precision >= criterion.min_precision,
            "recording_recall": self.recording_recall >= criterion.min_recording_recall,
        }


def evaluate(results: Sequence[WindowResult], threshold: float,
             reviews: dict[tuple[str, int, str], str] | None = None) -> Metrics:
    reviews = reviews or {}
    m = Metrics(threshold)
    found: dict[str, bool] = {}
    for w in results:
        predicted = set(w.predicted(threshold))
        truth = w.truth
        if truth == NONE:
            m.negative_windows += 1
            m.false_alarm_windows += bool(predicted)
        else:
            m.bird_windows += 1
            m.per_species[truth]["windows"] += 1
            hit = truth in predicted
            m.true_positives += hit
            m.per_species[truth]["tp"] += hit
            found[w.source.id] = found.get(w.source.id, False) or hit
        for name in predicted:
            m.events += 1
            m.per_species[name]["predicted"] += 1
            if name != truth:
                m.false_positives += 1
                m.per_species[name]["fp"] += 1
                if reviews.get((w.source.id, int(w.offset_s), name)) == "background":
                    m.reviewed_background += 1
    m.recordings = len(found)
    m.recordings_found = sum(found.values())
    return m


def confusion(results: Sequence[WindowResult], threshold: float) -> tuple[list[str], list[str], Counter]:
    rows = sorted({w.truth for w in results if w.truth != NONE}) + [NONE]
    counts: Counter = Counter()
    for w in results:
        top = w.top1(threshold)
        column = top if top in rows else "other"
        counts[(w.truth, column)] += 1
    columns = rows[:-1] + (["other"] if any(c == "other" for _, c in counts) else []) + [NONE]
    return rows, columns, counts


def disagreements(results: Sequence[WindowResult], threshold: float) -> list[tuple[WindowResult, str, float]]:
    out = []
    for w in results:
        for name, score in sorted(w.predicted(threshold).items(), key=lambda kv: -kv[1]):
            if name != w.truth:
                out.append((w, name, score))
    return out


def load_reviews(path: Path) -> dict[tuple[str, int, str], str]:
    """CSV with ``recording,offset_s,species,verdict`` (``background`` or ``false``)."""
    reviews = {}
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            verdict = row["verdict"].strip().lower()
            if verdict not in ("background", "false"):
                raise ValueError(f"verdict must be 'background' or 'false', not {verdict!r}")
            reviews[(row["recording"].strip(), int(float(row["offset_s"])), row["species"].strip())] = verdict
    return reviews


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def code(name: str) -> str:
    """Short column code: TURMER for Turdus merula."""
    if name in (NONE, "other"):
        return name
    genus, _, species = name.partition(" ")
    return (genus[:3] + species[:3]).upper()


def pct(value: float) -> str:
    return "n/a" if math.isnan(value) else f"{100 * value:.1f} %"


def sweep_table(results_ctx, results_plain, thresholds, reviews) -> list[str]:
    lines = ["| Threshold | Precision | Recall (windows) | F1 | False alarms on negatives | "
             "Recordings found | Precision without the seasonal filter |",
             "|---|---|---|---|---|---|---|"]
    for t in thresholds:
        m, p = evaluate(results_ctx, t, reviews), evaluate(results_plain, t, reviews)
        lines.append(
            f"| {t:.2f} | {pct(m.precision)} ({m.true_positives}/{m.events}) | {pct(m.recall)} "
            f"({m.true_positives}/{m.bird_windows}) | {m.f1:.2f} | {m.false_alarm_windows}/{m.negative_windows} | "
            f"{m.recordings_found}/{m.recordings} | {pct(p.precision)} ({p.true_positives}/{p.events}) |")
    return lines


def recommend(results, thresholds, reviews, criterion: Criterion = CRITERION) -> float | None:
    """Lowest threshold (highest recall) that meets every part of the criterion."""
    for t in sorted(thresholds):
        if all(evaluate(results, t, reviews).meets(criterion).values()):
            return t
    return None


def report(results_ctx, results_plain, *, threshold: float, filter_revision: str, model_version: str,
           sources_info: list[str], reviews, thresholds=THRESHOLDS,
           criterion: Criterion = CRITERION) -> tuple[str, bool]:
    m = evaluate(results_ctx, threshold, reviews)
    met = m.meets(criterion)
    verdict = lambda ok: "PASS" if ok else "FAIL"  # noqa: E731
    lines = [
        "## Quality criterion (ADR 0008)",
        "",
        f"Station setting: filter `{filter_revision}`, threshold {threshold:.2f}, model `{model_version}`.",
        "",
        "| Part | Required | Measured | Result |",
        "|---|---|---|---|",
        f"| False alarms on negative windows | ≤ {pct(criterion.max_false_alarm_rate)} | "
        f"{pct(m.false_alarm_rate)} ({m.false_alarm_windows}/{m.negative_windows}) | {verdict(met['false_alarm_rate'])} |",
        f"| Window precision (weak labels, before review) | ≥ {pct(criterion.min_precision)} | "
        f"{pct(m.precision)} ({m.true_positives}/{m.events}) | {verdict(met['precision'])} |",
        f"| Bird recordings where their species is found | ≥ {pct(criterion.min_recording_recall)} | "
        f"{pct(m.recording_recall)} ({m.recordings_found}/{m.recordings}) | {verdict(met['recording_recall'])} |",
        "",
        f"Window recall {pct(m.recall)} ({m.true_positives}/{m.bird_windows} labelled bird windows) is reported "
        "but has no minimum: with weak labels it is a lower bound (a labelled window may hold no song).",
    ]
    if reviews:
        lines.append(f"After the listening review, precision is {pct(m.precision_reviewed)} "
                     f"({m.true_positives + m.reviewed_background}/{m.events}): {m.reviewed_background} "
                     "detections were confirmed as real background birds.")
    lines += ["", "## Corpus", "", *sources_info, "",
              "## Per species at the station setting", "",
              "| Species | Labelled windows | Found (TP) | Recall | Predicted windows | Wrong predictions (FP) | Precision |",
              "|---|---|---|---|---|---|---|"]
    for name in sorted(m.per_species, key=lambda n: (-m.per_species[n]["windows"], n)):
        c = m.per_species[name]
        lines.append(f"| *{name}* | {c['windows']} | {c['tp']} | {pct(ratio(c['tp'], c['windows']))} | "
                     f"{c['predicted']} | {c['fp']} | {pct(ratio(c['predicted'] - c['fp'], c['predicted']))} |")
    rows, columns, counts = confusion(results_ctx, threshold)
    lines += ["", "## Confusion matrix (true label × top-1 prediction, windows)", "",
              "Codes: first three letters of genus and species. `other` is a species with no label in "
              "the corpus; `none` means no event.", "",
              "| True \\ predicted | " + " | ".join(code(c) for c in columns) + " | Total |",
              "|---" * (len(columns) + 2) + "|"]
    for r in rows:
        total = sum(counts[(r, c)] for c in columns)
        cells = " | ".join(str(counts[(r, c)] or "·") for c in columns)
        lines.append(f"| {code(r)} | {cells} | {total} |")
    lines += ["", "Codes: " + ", ".join(f"`{code(r)}` *{r}*" for r in rows if r != NONE) + ".", "",
              "## Threshold sweep", "",
              *sweep_table(results_ctx, results_plain, thresholds, reviews)]
    best = recommend(results_ctx, thresholds, reviews, criterion)
    lines += ["", "Lowest threshold meeting the whole criterion: "
              + (f"**{best:.2f}**." if best is not None else "**none** of the thresholds tried.")]
    wrong = disagreements(results_ctx, threshold)
    lines += ["", f"## Detections that disagree with the labels ({len(wrong)})", "",
              "Listen to the public recording at the given second and record the verdict in a review CSV "
              "(`recording,offset_s,species,verdict` with `background` or `false`).", "",
              "| Recording | Label | Offset | Detected | Score | Review | Source |", "|---|---|---|---|---|---|---|"]
    for w, name, score in wrong:
        review = reviews.get((w.source.id, int(w.offset_s), name), "pending")
        source = f"[page]({w.source.page_url})" if w.source.page_url else "generated"
        lines.append(f"| {w.source.id} | {w.truth} | {w.offset_s:.0f} s | *{name}* | {score:.2f} | {review} | {source} |")
    ok = all(met.values())
    return "\n".join(lines), ok


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m txori_kantua.audio.quality", description=__doc__.split("\n\n")[0])
    p.add_argument("--model-dir", default=str(DEFAULT_MODEL_DIR))
    p.add_argument("--precision", choices=PRECISIONS, default="fp32")
    p.add_argument("--threads", type=int, default=1)
    p.add_argument("--cache", default=str(corpus.DEFAULT_CACHE))
    p.add_argument("--observed-at", default=DEFAULT_OBSERVED_AT)
    p.add_argument("--review", help="CSV with the listening review of disagreeing detections")
    p.add_argument("--thresholds", type=float, nargs="*", default=list(THRESHOLDS))
    add_filter_arguments(p)
    return p


def describe_sources(recordings, synthetic, windows_per: dict[str, int]) -> list[str]:
    birds = [r for r in recordings if r.kind == "bird"]
    negatives = [r for r in recordings if r.kind == "negative"]
    lines = [f"{sum(windows_per[r.id] for r in birds)} labelled bird windows from {len(birds)} recordings of "
             f"{len({r.label for r in birds})} species; {sum(windows_per[r.id] for r in negatives)} windows from "
             f"{len(negatives)} recordings without birds or voices; {sum(windows_per[s.id] for s in synthetic)} "
             f"generated negative windows. Licences and authors are in `quality_corpus.json`.", "",
             "| Id | Label | Windows | Licence | Author |", "|---|---|---|---|---|"]
    lines += [f"| [{r.id}]({r.page_url}) | {r.label or 'none'} | {windows_per[r.id]} | {r.license} | {r.author} |"
              for r in recordings]
    lines += [f"| {s.id} | none (generated: {s.generator}) | {windows_per[s.id]} | — | — |" for s in synthetic]
    return lines


def main(argv: Sequence[str] | None = None, *,
         model_loader: Callable[..., Any] = BirdNet.from_dir,
         decoder: Callable[[Path], np.ndarray] = corpus.decode,
         fetcher: Callable[..., list[Path]] = corpus.fetch,
         manifest: Path = MANIFEST) -> int:
    args = build_parser().parse_args(argv)
    recordings, synthetic, _ = load_manifest(manifest)
    paths = fetcher(recordings, Path(args.cache))
    sources = [(rec, list(corpus.windows(decoder(path)))) for rec, path in zip(recordings, paths)]
    sources += [(item, synthetic_windows(item)) for item in synthetic]
    windows_per = {source.id: len(pieces) for source, pieces in sources}
    model = model_loader(args.model_dir, args.precision, num_threads=args.threads)
    floor = min(args.thresholds)
    if args.threshold_only:
        station = ConfidenceFilter(0.5 if args.threshold is None else args.threshold)
        context = ConfidenceFilter(floor)
    else:
        station = load_filter_config(args.filter, threshold=args.threshold)
        context = load_filter_config(args.filter, threshold=min(floor, station.threshold))
    results_ctx, inference = run(model, context, sources, observed_at=args.observed_at)
    results_plain, _ = run(model, ConfidenceFilter(floor), sources, observed_at=args.observed_at)
    reviews = load_reviews(Path(args.review)) if args.review else {}
    body, ok = report(results_ctx, results_plain, threshold=station.threshold,
                      filter_revision=station.revision, model_version=inference.version,
                      sources_info=describe_sources(recordings, synthetic, windows_per),
                      reviews=reviews, thresholds=args.thresholds)
    errors = inference.stats.get("errors", 0)
    print("\n".join([
        "# Issue #25 — recognition quality on the authorised labelled corpus",
        "",
        header("#25", module="txori_kantua.audio.quality"),
        "- **Expected result:** the quality criterion of ADR 0008 is met at the station setting",
        f"- **Observed result:** {'PASS' if ok and not errors else 'FAIL'}"
        + (f"; {errors} windows failed in the model" if errors else ""),
        "- **Limitations and pending tests:** _fill in_ (public recordings, not the station's microphone; "
        "weak labels; see docs/recognition-quality.md)",
        "",
        body,
    ]))
    return 0 if ok and not errors else 1


if __name__ == "__main__":
    sys.exit(main())
