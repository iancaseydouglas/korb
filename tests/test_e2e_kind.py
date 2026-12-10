"""Real flow against a kind cluster: up, health gate, break, diagnose, reset.

Skipped only when `docker` or `kind` (or `kubectl`) is not on PATH: the flow needs a container
runtime and kind to create the korb-poc cluster, and neither exists on machines without them.
The Cilium parametrization additionally needs `cilium` (cilium-cli) on PATH and a kernel with
eBPF support; it is skipped in the same way when cilium-cli is missing.
"""
import json
import os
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


def sh(*args, check=True, cni="kindnet"):
    env = {**os.environ, "CNI": cni, "KORB_NO_INSTALL": "1"}
    return subprocess.run(list(args), capture_output=True, text=True, check=check, timeout=1800, env=env)


def diagnose_json(namespace=None):
    cmd = [KORB, "diagnose", "--json", "--config", CONFIG]
    if namespace:
        cmd += ["--namespace", namespace]
    return json.loads(sh(*cmd).stdout)


@pytest.fixture(scope="module", params=["kindnet", "cilium"])
def cluster(request):
    cni = request.param
    if cni == "cilium" and shutil.which("cilium") is None:
        pytest.skip("requires cilium-cli (cilium) on PATH for the Cilium parametrization")
    sh(SCRIPT, "up", cni=cni)
    yield cni
    sh(SCRIPT, "down", check=False, cni=cni)


def test_healthy_cluster_has_no_high_or_critical_findings(cluster):
    findings = diagnose_json()["findings"]
    assert [f for f in findings if f["severity"] in ("high", "critical")] == []


def test_health_gate_passes_with_zero_findings(cluster):
    sh(SCRIPT, "health", cni=cluster)
    assert diagnose_json()["findings"] == []
    assert sh(SCRIPT, "cni", cni=cluster).stdout.strip() == cluster


def test_second_up_is_idempotent_and_a_cni_mismatch_is_refused(cluster):
    sh(SCRIPT, "up", cni=cluster)
    other = "cilium" if cluster == "kindnet" else "kindnet"
    r = sh(SCRIPT, "up", check=False, cni=other)
    assert r.returncode != 0 and "make down" in r.stderr


@pytest.mark.parametrize("name", SCENARIOS)
def test_break_diagnose_reset(cluster, name):
    n = str(int(name[:2]))
    exp = json.loads((ROOT / "poc" / "scenarios" / name / "expected.json").read_text())
    sh(SCRIPT, "break", n, cni=cluster)
    try:
        sh(SCRIPT, "verify", n, cni=cluster)
        ids = {f["rule"] for f in diagnose_json(exp["namespace"])["findings"]}
        assert exp["rule_id"] in ids
    finally:
        sh(SCRIPT, "reset", n, cni=cluster)
    assert diagnose_json(exp["namespace"])["findings"] == []
    sh(SCRIPT, "recheck", cni=cluster)
