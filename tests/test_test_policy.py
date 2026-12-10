"""The test suite's own rules (issue #27).

* Hardware tests are marked and only run on the Pi; no other test touches a
  hardware library.
* CI uses no secrets and never selects hardware tests.
* docs/testing.md names only tests that exist and covers every interface and
  every deliberate break of tools/contract_mutations.py.
"""

import ast
import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
TESTING = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
HARDWARE_LIBRARIES = ("smbus2", "smbus", "lgpio", "gpiod", "grove", "RPi", "spidev")


def load_mutations():
    spec = importlib.util.spec_from_file_location("contract_mutations", ROOT / "tools" / "contract_mutations.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


def module_markers(path):
    """Marker names in a module-level ``pytestmark``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "pytestmark" for t in node.targets):
            return set(re.findall(r"pytest\.mark\.(\w+)", ast.unparse(node.value)))
    return set()


def test_every_hardware_test_module_is_marked():
    modules = sorted((TESTS / "hardware").glob("test_*.py"))
    assert modules
    for module in modules:
        assert "hardware" in module_markers(module), module.name


def test_no_test_outside_tests_hardware_imports_a_hardware_library():
    offenders = []
    for path in TESTS.rglob("*.py"):
        if "hardware" in path.relative_to(TESTS).parts[:1]:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            offenders += [f"{path.relative_to(ROOT)}: {n}" for n in names
                          if n.split(".")[0] in HARDWARE_LIBRARIES]
    assert not offenders, offenders


def test_every_marker_is_registered_and_documented():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    registered = {m.split(":")[0].strip() for m in config["tool"]["pytest"]["ini_options"]["markers"]}
    assert registered == {"hardware", "broker", "model"}
    for marker in registered:
        assert f"| `{marker}` |" in TESTING, marker


def test_ci_uses_no_secrets_and_never_runs_hardware_tests():
    text = WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read"}
    assert "secrets." not in text and "self-hosted" not in text
    runs = [step.get("run", "") for job in workflow["jobs"].values() for step in job["steps"]]
    pytest_runs = [r for r in runs if "pytest" in r]
    assert pytest_runs
    for run in pytest_runs:
        if "--collect-only" in run:
            continue
        assert re.search(r"not hardware", run), f"a CI pytest run may select hardware tests: {run}"


def test_ci_has_the_four_documented_jobs_on_every_pull_request():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))  # YAML 1.1 reads "on" as True
    assert "pull_request" in triggers
    assert set(workflow["jobs"]) == {"unit", "integration", "mutations", "model"}
    for job in workflow["jobs"]:
        assert f"| `{job}`" in TESTING, job


REFERENCE = re.compile(r"`(tests/[\w/]+\.py)(?:::(\w+))?`")


def test_every_test_named_in_the_testing_guide_exists():
    references = REFERENCE.findall(TESTING)
    assert len(references) >= 30
    missing = []
    for path, name in references:
        file = ROOT / path
        if not file.is_file():
            missing.append(path)
        elif name and not re.search(rf"^\s*def {name}\(", file.read_text(encoding="utf-8"), re.M):
            missing.append(f"{path}::{name}")
    assert not missing, missing


def test_every_interface_of_the_registry_is_in_the_testing_guide():
    registry = (ROOT / "docs" / "interfaces.md").read_text(encoding="utf-8")
    topics = set(re.findall(r"`txori/v1/\{station_id\}/(\w+)", registry))
    assert topics == {"detections", "environment", "health", "availability"}
    for topic in topics:
        assert f"| MQTT {topic} |" in TESTING, topic
    for interface in ("messaging.publisher", "Inference output", "Sensor adapters", "ES/EU/EN name catalogue"):
        assert interface in registry and interface in TESTING, interface


def test_every_deliberate_break_applies_and_is_documented():
    mutations = load_mutations()
    for mutation in mutations.MUTATIONS:
        assert mutations.check_applies(mutation) is None, (mutation.id, mutations.check_applies(mutation))
        assert f"`{mutation.id}`" in TESTING, mutation.id
    assert len({m.id for m in mutations.MUTATIONS}) == len(mutations.MUTATIONS)


def test_hardware_tests_skip_off_the_pi(tmp_path):
    from conftest import raspberry_pi_model

    assert raspberry_pi_model(tmp_path / "missing") is None
    (tmp_path / "model").write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\0")
    assert raspberry_pi_model(tmp_path / "model") == "Raspberry Pi 5 Model B Rev 1.0"
    (tmp_path / "other").write_bytes(b"Some Laptop\0")
    assert raspberry_pi_model(tmp_path / "other") is None


@pytest.mark.parametrize("break_id", ["detection-confidence-range"])
def test_one_mutation_really_breaks_the_contract(tmp_path, break_id):
    """Fast in-process version of the CI job: the broken schema rejects nothing it should."""
    from jsonschema import Draft202012Validator

    mutations = load_mutations()
    mutation = next(m for m in mutations.MUTATIONS if m.id == break_id)
    schema = json.loads((ROOT / mutation.path).read_text().replace(mutation.old, mutation.new, 1))
    example = json.loads((ROOT / "contracts/examples/invalid/detection.confidence-above-one.json").read_text())
    confidence_only = {"type": "object", "properties": {"confidence": schema["properties"]["confidence"]}}
    assert Draft202012Validator(confidence_only).is_valid(example["event"])  # the guard is gone
