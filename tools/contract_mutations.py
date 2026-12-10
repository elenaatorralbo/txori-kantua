#!/usr/bin/env python3
"""Break each interface on purpose and check that its tests notice (issue #27).

A regression suite is only worth something if it fails when an interface
changes. This tool copies the tracked files of the repository to a temporary
directory, applies **one** deliberate break at a time (a schema limit, a
required field, a topic, an idempotency check...), runs the tests that guard
that interface and expects them to **fail**. It then restores the file and
moves to the next break.

    python tools/contract_mutations.py            # all mutations, Markdown report on stdout
    python tools/contract_mutations.py --list     # what would be broken, without running
    python tools/contract_mutations.py --only detection-confidence-range

Exit code 0 only if the unmodified copy passes and every mutation is caught
("killed"). A mutation that survives means a contract can be broken without
any test failing: add the missing test, do not delete the mutation.

The repository itself is never modified. No hardware, broker, model or
network is needed: only the ``not hardware and not broker and not model``
tests run.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKERS = "not hardware and not broker and not model"


@dataclass(frozen=True)
class Mutation:
    id: str
    interface: str
    path: str
    old: str
    new: str
    tests: tuple[str, ...]
    what: str


MUTATIONS: tuple[Mutation, ...] = (
    Mutation("detection-confidence-range", "MQTT detections",
             "contracts/mqtt/detection.schema.json", '"maximum": 1,', '"maximum": 2,',
             ("tests/contracts/test_mqtt_contracts.py",), "confidence may exceed 1"),
    Mutation("detection-open-fields", "MQTT detections",
             "contracts/mqtt/detection.schema.json",
             '"type": "object",\n  "additionalProperties": false,\n  "required": [',
             '"type": "object",\n  "additionalProperties": true,\n  "required": [',
             ("tests/contracts/test_mqtt_contracts.py",), "extra fields (e.g. audio) accepted"),
    Mutation("detection-model-optional", "MQTT detections",
             "contracts/mqtt/detection.schema.json", '"confidence",\n    "model"\n  ]', '"confidence"\n  ]',
             ("tests/contracts/test_mqtt_contracts.py",), "model version no longer required"),
    Mutation("environment-unit", "MQTT environment",
             "contracts/mqtt/environment.schema.json", '{ "const": "degC" }', '{ "const": "C" }',
             ("tests/contracts/test_mqtt_contracts.py",), "temperature unit renamed"),
    Mutation("health-cpu-range", "MQTT health",
             "contracts/mqtt/health.schema.json", '"maximum": 100,', '"maximum": 1000,',
             ("tests/contracts/test_mqtt_contracts.py",), "CPU percentage above 100 accepted"),
    Mutation("availability-status", "MQTT availability",
             "contracts/mqtt/availability.schema.json", '"enum": ["online", "offline"],', '"enum": ["online"],',
             ("tests/contracts/test_mqtt_contracts.py",), "Last Will status 'offline' removed"),
    Mutation("timestamp-offsets", "All MQTT messages",
             "contracts/mqtt/common.schema.json", '(\\\\.[0-9]{1,9})?Z$"',
             '(\\\\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})$"',
             ("tests/contracts/test_mqtt_contracts.py",), "timestamps with a UTC offset accepted"),
    Mutation("topic-root", "MQTT topics",
             "src/txori_kantua/messaging/topics.py", 'TOPIC_ROOT = "txori"', 'TOPIC_ROOT = "txori2"',
             ("tests/contracts/test_mqtt_contracts.py", "tests/messaging"), "topic tree renamed"),
    Mutation("payload-limit", "MQTT size limit",
             "src/txori_kantua/messaging/contracts.py", "MAX_PAYLOAD_BYTES = 16 * 1024",
             "MAX_PAYLOAD_BYTES = 64 * 1024",
             ("tests/contracts/test_mqtt_contracts.py", "tests/messaging/test_acl_file.py"),
             "payload limit no longer matches the broker"),
    Mutation("event-id-random", "Event identity",
             "src/txori_kantua/messaging/events.py",
             'return str(uuid.uuid5(_NAMESPACE, "\\x1f".join(str(p) for p in parts)))',
             "return str(uuid.uuid4())",
             ("tests/contracts/test_mqtt_contracts.py", "tests/messaging/test_detection_publisher.py"),
             "stable event_id becomes random (retries would duplicate)"),
    Mutation("storage-duplicates", "Ingest → SQLite idempotency",
             "src/txori_kantua/storage.py", "                if old:\n", "                if False and old:\n",
             ("tests/storage",), "a redelivered event is inserted again"),
    Mutation("openapi-path", "REST API",
             "contracts/openapi.yaml", "\n  /detections:\n", "\n  /detection:\n",
             ("tests/contracts/test_openapi_contract.py", "tests/api"), "detections endpoint renamed"),
    Mutation("api-page-limit", "REST API",
             "src/txori_kantua/api.py", "1 <= int(raw_limit) <= 500", "1 <= int(raw_limit) <= 999",
             ("tests/api",), "page size above the documented 500"),
    Mutation("lcd-timeout", "LCD station",
             "src/txori_kantua/display.py", "timeout_ms=20000", "timeout_ms=30000",
             ("tests/test_display.py", "tests/test_lcd_station.py"), "screen stays on 30 s instead of 20 s"),
    Mutation("filter-threshold-edge", "Inference filter",
             "src/txori_kantua/audio/filtering.py",
             "if candidate.confidence < self.threshold_for(", "if candidate.confidence <= self.threshold_for(",
             ("tests/audio/test_filtering.py",), "a score exactly at the threshold is rejected"),
    Mutation("human-classes", "Inference privacy",
             "src/txori_kantua/audio/birdnet.py", "return self.scientific_name != self.common_name",
             "return True", ("tests/audio/test_birdnet.py", "tests/audio/test_inference.py"),
             "'Human vocal' could become a published candidate"),
)


def tracked_files(root: Path = ROOT) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
    return [p for p in out.stdout.decode().split("\0") if p]


def copy_repository(destination: Path, root: Path = ROOT) -> None:
    for relative in tracked_files(root):
        source = root / relative
        if source.is_symlink() or not source.is_file():
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def check_applies(mutation: Mutation, root: Path = ROOT) -> str | None:
    """``None`` if the text to break occurs exactly once, else the problem."""
    path = root / mutation.path
    if not path.is_file():
        return f"{mutation.path} does not exist"
    count = path.read_text(encoding="utf-8").count(mutation.old)
    if count != 1:
        return f"text to break occurs {count} times in {mutation.path} (expected exactly once)"
    for test in mutation.tests:
        if not (root / test).exists():
            return f"test path {test} does not exist"
    return None


def run_pytest(copy: Path, tests: tuple[str, ...] | list[str], timeout: float = 600) -> tuple[int, float, str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(copy / "src")}
    command = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "-m", MARKERS, *tests]
    started = time.monotonic()
    result = subprocess.run(command, cwd=copy, env=env, capture_output=True, text=True, timeout=timeout)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return result.returncode, time.monotonic() - started, lines[-1] if lines else ""


def mutate_and_run(copy: Path, mutation: Mutation) -> tuple[bool, float, str]:
    """Returns ``(killed, seconds, pytest summary)``; the file is always restored."""
    path = copy / mutation.path
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace(mutation.old, mutation.new, 1), encoding="utf-8")
    try:
        code, seconds, summary = run_pytest(copy, mutation.tests)
    finally:
        path.write_text(original, encoding="utf-8")
    # 1 = tests failed: the break was caught. 2-4 = collection or usage error,
    # which also means the interface change did not go unnoticed, but say so.
    return code != 0, seconds, summary if code in (0, 1) else f"exit {code}: {summary}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--list", action="store_true", help="list the mutations and check that they apply")
    p.add_argument("--only", nargs="*", metavar="ID", help="run only these mutations")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    chosen = [m for m in MUTATIONS if not args.only or m.id in args.only]
    unknown = set(args.only or ()) - {m.id for m in MUTATIONS}
    if unknown:
        print(f"unknown mutation(s): {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    problems = {m.id: p for m in chosen if (p := check_applies(m))}
    if args.list or problems:
        for m in chosen:
            print(f"{m.id:28} {m.interface:28} {m.what}" + (f"  !! {problems[m.id]}" if m.id in problems else ""))
        return 1 if problems else 0

    with tempfile.TemporaryDirectory(prefix="txori-mutations-") as tmp:
        copy = Path(tmp)
        copy_repository(copy)
        targets = sorted({t for m in chosen for t in m.tests})
        code, seconds, summary = run_pytest(copy, targets)
        print("# Contract mutation check (issue #27)\n")
        print(f"Baseline, unmodified copy, {len(targets)} test paths: "
              f"{'PASS' if code == 0 else 'FAIL'} in {seconds:.1f} s ({summary}).\n")
        if code != 0:
            print("The unmodified copy must pass before mutations mean anything.")
            return 1
        print("| Mutation | Interface | Deliberate break | Guarding tests | Result |")
        print("|---|---|---|---|---|")
        survived = 0
        for m in chosen:
            killed, seconds, summary = mutate_and_run(copy, m)
            survived += not killed
            result = f"caught ({summary}, {seconds:.1f} s)" if killed else f"**SURVIVED** ({summary})"
            tests = ", ".join(f"`{t}`" for t in m.tests)
            print(f"| `{m.id}` | {m.interface} | {m.what} (`{m.path}`) | {tests} | {result} |", flush=True)
        print(f"\n{len(chosen) - survived} of {len(chosen)} deliberate breaks caught.")
        return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
