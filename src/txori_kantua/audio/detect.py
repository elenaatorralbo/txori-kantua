"""Normalized detections from the authorised corpus (evidence of issue #16).

Runs every 3 s window of the five-recording corpus of #8 through the same
path the station uses (16-bit PCM window → :class:`Inference` → filter →
validated v1 detection event) and writes a Markdown report::

    python -m txori_kantua.audio.detect --model-dir /opt/txori-kantua/models > report.md

The corpus windows get fixed, synthetic observation times (``--observed-at``,
one hour apart per recording, 3 s apart per window), so two runs with the same
model must produce byte-identical events. The report checks:

1. the runs produce the same events (same SHA-256 of their canonical JSON);
2. every event validates, its confidence is in [0, 1] and it records the
   model version;
3. inference latency p95 is within ADR 0001's budget (1.0 s per window).

The recordings are public, licensed and contain no voices (#8); only their
detection metadata appears in the report or in ``--events``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np

from . import corpus
from .birdnet import DEFAULT_MODEL_DIR, PRECISIONS, BirdNet
from .filtering import ConfidenceFilter, add_filter_arguments, filter_from_args, load_filter_config
from .mic_check import header
from .pipeline import LATENCY_BUDGET_S, Inference, WindowPool
from ..messaging.timestamps import format_timestamp, parse_timestamp

#: Spring dawn: every corpus species is resident and singing in the Basque Country.
DEFAULT_OBSERVED_AT = "2026-05-15T05:00:00.000Z"
STATION_ID = "corpus-station"


def to_pcm16(samples: np.ndarray, out: bytearray) -> None:
    """Quantise a float window to 16-bit PCM, as ``arecord`` would deliver it."""
    if samples.size * 2 != len(out):
        raise ValueError("window size does not match the buffer")
    pcm = np.frombuffer(out, dtype="<i2")
    try:
        np.clip(np.rint(samples * 32768.0), -32768, 32767, out=samples)
        pcm[:] = samples
    finally:
        del pcm


def canonical(events: Iterable[dict[str, Any]]) -> bytes:
    return "\n".join(json.dumps(e, sort_keys=True, separators=(",", ":")) for e in events).encode()


@dataclass
class RecordingResult:
    recording: corpus.Recording
    windows: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)
    species: Counter = field(default_factory=Counter)

    @property
    def expected_windows(self) -> int:
        """Windows with at least one event for the recording's own species."""
        return len({e["observed_at"] for e in self.events
                    if e["species"]["scientific_name"] == self.recording.species})

    @property
    def expected_max(self) -> float | None:
        values = [e["confidence"] for e in self.events
                  if e["species"]["scientific_name"] == self.recording.species]
        return max(values, default=None)


@dataclass
class CorpusRun:
    recordings: list[RecordingResult]
    stats: dict[str, int]
    latency: dict[str, Any]
    candidate_floor: float
    filter_stats: dict[str, int] = field(default_factory=dict)

    @property
    def events(self) -> list[dict[str, Any]]:
        return [e for r in self.recordings for e in r.events]

    @property
    def digest(self) -> str:
        return hashlib.sha256(canonical(self.events)).hexdigest()


def run_corpus(model, filter_, decoded: Sequence[tuple[corpus.Recording, np.ndarray]], *,
               observed_at: str = DEFAULT_OBSERVED_AT, candidate_floor: float | None = None) -> CorpusRun:
    """One pass over the corpus with a fresh :class:`Inference` (same model)."""
    inference = Inference(model, filter_, STATION_ID, candidate_floor=candidate_floor)
    pool = WindowPool(1)
    base = parse_timestamp(observed_at)
    results = []
    for number, (recording, samples) in enumerate(decoded):
        result = RecordingResult(recording)
        start = base + timedelta(hours=number)
        for index, piece in enumerate(corpus.windows(samples)):
            window = pool.acquire()
            to_pcm16(piece.copy(), window.pcm)
            window.observed_at = format_timestamp(start + timedelta(seconds=3 * index))
            try:
                events = inference.process(window)  # releases the window
            except Exception:  # counted by Inference (input or model error)
                events = []
            result.windows += 1
            result.events += events
            result.species.update(e["species"]["scientific_name"] for e in events)
        results.append(result)
    return CorpusRun(results, dict(inference.stats), inference.latency(), inference.candidate_floor,
                     dict(filter_.stats))


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.0f} %" if whole else "n/a"


def check_events(events: Sequence[dict[str, Any]], version: str) -> list[str]:
    problems = []
    for event in events:
        confidence = event["confidence"]
        if not 0 <= confidence <= 1:
            problems.append(f"{event['event_id']}: confidence {confidence} outside [0, 1]")
        if round(confidence, 4) != confidence:
            problems.append(f"{event['event_id']}: confidence {confidence} has more than 4 decimals")
        if event["model"] != {"name": "BirdNET", "version": version}:
            problems.append(f"{event['event_id']}: model {event['model']} is not {version}")
    return problems


def report(runs: Sequence[CorpusRun], model, filter_, *, observed_at: str) -> tuple[str, bool]:
    first = runs[0]
    version = model.version()
    problems = check_events(first.events, version)
    same = len({run.digest for run in runs}) == 1
    reproducible = same and bool(first.events) and len(runs) > 1
    latency = first.latency
    within = bool(latency["within_budget"])
    verdict = lambda ok: "PASS" if ok else "FAIL"  # noqa: E731
    stats = first.stats
    errors = stats.get("errors", 0)
    lines = [
        "## Criteria",
        "",
        "| Criterion of #16 | Result |",
        "|---|---|",
        f"| Authorised corpus produces reproducible normalized events | {verdict(reproducible and not errors)} "
        f"({len(runs)} runs, {len(first.events)} events each, digests {'identical' if same else 'DIFFERENT'}) |",
        f"| Confidence in [0, 1] and model version recorded | {verdict(not problems and bool(first.events))} |",
        f"| Latency p95 within the agreed budget | {verdict(within)} (p95 {latency['p95_s'] * 1000:.0f} ms, "
        f"budget {latency['budget_s'] * 1000:.0f} ms) |",
        "",
        "## Model and filter",
        "",
        f"- Model: `{model.model_path.name}`, version `{version}`, runtime {model.runtime_name} "
        f"{model.runtime_version}, threads {model.num_threads or 'default'}, {len(model.labels)} labels.",
        f"- Filter: `{getattr(filter_, 'revision', type(filter_).__name__)}`, threshold "
        f"{getattr(filter_, 'threshold', 'n/a')}; candidate floor {first.candidate_floor}.",
        "- Filter decisions on candidates (first run): "
        + (", ".join(f"{k} {v}" for k, v in sorted(first.filter_stats.items())) or "none") + ".",
        f"- Observation times: synthetic, from `{observed_at}` (one hour per recording, 3 s per window).",
        "",
        "## Windows",
        "",
        "| Counter (first run) | Value |",
        "|---|---|",
        *(f"| {name} | {stats.get(name, 0)} |" for name in
          ("processed", "empty", "candidates", "detections", "errors", "input_errors", "model_errors",
           "over_budget")),
        "",
        f"Latency over {latency['windows']} windows: p50 {latency['p50_s'] * 1000:.0f} ms, "
        f"p95 {latency['p95_s'] * 1000:.0f} ms, max {latency['max_s'] * 1000:.0f} ms.",
        "",
        "## Detections per recording (first run)",
        "",
        "| Recording | Expected species | Windows | Windows with the expected species | Best score of it | Other species (events) |",
        "|---|---|---|---|---|---|",
    ]
    for r in first.recordings:
        others = ", ".join(f"{name} ({n})" for name, n in r.species.most_common()
                           if name != r.recording.species) or "none"
        best = "—" if r.expected_max is None else f"{r.expected_max:.2f}"
        lines.append(f"| {r.recording.id} | *{r.recording.species}* | {r.windows} | "
                     f"{r.expected_windows} ({_pct(r.expected_windows, r.windows)}) | {best} | {others} |")
    lines += ["", "Scores are model scores, not probabilities: a 0.9 is not \"90 % certain\". "
              "Recognition quality is measured in #25, not here.", "",
              "## Reproducibility", "", "| Run | Events | SHA-256 of the canonical events |", "|---|---|---|"]
    lines += [f"| {n} | {len(run.events)} | `{run.digest[:16]}…` |" for n, run in enumerate(runs, 1)]
    if problems:
        lines += ["", "## Problems", ""] + [f"- {p}" for p in problems[:20]]
    if first.events:
        lines += ["", "## Example event", "", "```json", json.dumps(first.events[0], indent=2), "```"]
    ok = reproducible and not errors and not problems and within
    return "\n".join(lines), ok


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m txori_kantua.audio.detect",
                                description=__doc__.split("\n\n")[0])
    p.add_argument("--model-dir", default=str(DEFAULT_MODEL_DIR))
    p.add_argument("--precision", choices=PRECISIONS, default="fp32")
    p.add_argument("--threads", type=int, default=1)
    p.add_argument("--runs", type=int, default=2, help="passes over the corpus (≥ 2 to check reproducibility)")
    p.add_argument("--observed-at", default=DEFAULT_OBSERVED_AT,
                   help="synthetic start time of the first window (RFC 3339 UTC)")
    p.add_argument("--cache", default=str(corpus.DEFAULT_CACHE), help="corpus cache directory")
    p.add_argument("--events", help="also write the first run's events as JSON lines here")
    p.add_argument("--sweep", type=float, nargs="*", metavar="T",
                   help="also tabulate thresholds T (default 0.1 0.3 0.5 0.7 0.9) with and without context")
    add_filter_arguments(p)
    return p


def make_filter(args: argparse.Namespace):
    return filter_from_args(args)


SWEEP = (0.1, 0.3, 0.5, 0.7, 0.9)


def sweep(model, decoded, config_path, thresholds: Sequence[float], *, observed_at: str) -> str:
    """Own-species windows and other-species events per threshold, with and without context.

    One pass accepts everything above the candidate floor without context, a
    second applies the seasonal/regional allowlist only; each threshold is then
    applied to the scores. "Other species" in a single-species recording are
    not necessarily wrong (birds sing together), so they only indicate how
    much each setting lets through; #25 measures real precision.
    """
    floor = min(thresholds)
    plain = run_corpus(model, ConfidenceFilter(floor), decoded, observed_at=observed_at)
    context = run_corpus(model, load_filter_config(config_path, threshold=floor), decoded,
                         observed_at=observed_at)
    total = sum(r.windows for r in plain.recordings)

    def own_windows(run, t):
        return sum(len({e["observed_at"] for e in r.events if e["confidence"] >= t
                        and e["species"]["scientific_name"] == r.recording.species}) for r in run.recordings)

    def others(run, t):
        return sum(1 for r in run.recordings for e in r.events if e["confidence"] >= t
                   and e["species"]["scientific_name"] != r.recording.species)

    lines = ["| Threshold | Windows with the recording's species | Other-species events, no context | "
             "Other-species events, with the allowlist |", "|---|---|---|---|"]
    for t in sorted(thresholds):
        lines.append(f"| {t:.2f} | {own_windows(plain, t)} of {total} | {others(plain, t)} | {others(context, t)} |")
    rejected = sorted({e["species"]["scientific_name"] for r in plain.recordings for e in r.events}
                      - {e["species"]["scientific_name"] for r in context.recordings for e in r.events})
    lines += ["", "Removed by the allowlist at any threshold: "
              + (", ".join(f"*{n}*" for n in rejected) or "nothing") + "."]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *,
         model_loader: Callable[..., Any] = BirdNet.from_dir,
         decoder: Callable[[Path], np.ndarray] = corpus.decode,
         fetcher: Callable[..., list[Path]] = corpus.fetch) -> int:
    args = build_parser().parse_args(argv)
    if args.runs < 1 or args.threads < 1:
        print("--runs and --threads must be at least 1", file=sys.stderr)
        return 2
    parse_timestamp(args.observed_at)
    recordings = corpus.load_manifest()
    paths = fetcher(recordings, Path(args.cache))
    decoded = [(rec, decoder(path)) for rec, path in zip(recordings, paths)]
    model = model_loader(args.model_dir, args.precision, num_threads=args.threads)
    runs = [run_corpus(model, make_filter(args), decoded, observed_at=args.observed_at)
            for _ in range(args.runs)]
    body, ok = report(runs, model, make_filter(args), observed_at=args.observed_at)
    if args.sweep is not None and not args.threshold_only:
        body += "\n\n## Threshold sweep\n\n" + sweep(model, decoded, args.filter, args.sweep or SWEEP,
                                                        observed_at=args.observed_at)
    if args.events:
        Path(args.events).write_bytes(canonical(runs[0].events) + b"\n")
    print("\n".join([
        "# Issue #16 — normalized detections from the authorised corpus",
        "",
        header("#16", module="txori_kantua.audio.detect"),
        "- **Expected result:** identical events in every run; valid events with confidence in [0, 1] "
        f"and the model version; p95 ≤ {LATENCY_BUDGET_S:.1f} s",
        f"- **Observed result:** {'PASS' if ok else 'FAIL'}, see the criteria below",
        "- **Limitations and pending tests:** _fill in_ (a run off the Pi is not Pi evidence)",
        "",
        body,
    ]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
