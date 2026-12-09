"""Real flow against a kind cluster: up, break, diagnose, reset.

Skipped only when `docker` or `kind` (or `kubectl`) is not on PATH: the flow needs a container
runtime and kind to create the korb-poc cluster, and neither exists on machines without them.
"""
import json
import shutil
import subprocess

import pytest

from conftest import ROOT

MISSING = [t for t in ("docker", "kind", "kubectl") if shutil.which(t) is None]
pytestmark = pytest.mark.skipif(
    bool(MISSING), reason=f"requires docker, kind and kubectl on PATH (missing: {', '.join(MISSING)})")

SCRIPT = str(ROOT / "poc" / "kind-bootstrap.sh")
KORB = str(ROOT / ".venv" / "bin" / "korb")
CONFIG = str(ROOT / "examples" / "korb.json")
SCENARIOS = sorted(p.name for p in (ROOT / "poc" / "scenarios").iterdir() if p.is_dir())


def sh(*args, check=True):
    return subprocess.run(list(args), capture_output=True, text=True, check=check, timeout=900)


def diagnose_json(namespace=None):
    cmd = [KORB, "diagnose", "--json", "--config", CONFIG]
    if namespace:
        cmd += ["--namespace", namespace]
    return json.loads(sh(*cmd).stdout)


@pytest.fixture(scope="module")
def cluster():
    sh(SCRIPT, "up")
    yield
    sh(SCRIPT, "down", check=False)


def test_healthy_cluster_has_no_high_or_critical_findings(cluster):
    findings = diagnose_json()["findings"]
    assert [f for f in findings if f["severity"] in ("high", "critical")] == []


@pytest.mark.parametrize("name", SCENARIOS)
def test_break_diagnose_reset(cluster, name):
    n = str(int(name[:2]))
    exp = json.loads((ROOT / "poc" / "scenarios" / name / "expected.json").read_text())
    sh(SCRIPT, "break", n)
    try:
        sh(SCRIPT, "verify", n)
        ids = {f["rule"] for f in diagnose_json(exp["namespace"])["findings"]}
        assert exp["rule_id"] in ids
    finally:
        sh(SCRIPT, "reset", n)
    assert diagnose_json(exp["namespace"])["findings"] == []
