"""poc/healthgate.py: node/pod/diagnose decisions on JSON samples, and its CLI."""
import importlib.util
import json
import subprocess
import sys

import pytest

from conftest import ROOT

GATE = ROOT / "poc" / "healthgate.py"
spec = importlib.util.spec_from_file_location("healthgate", GATE)
hg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hg)


def node(name, ready="True", reason=None):
    cond = {"type": "Ready", "status": ready}
    if reason:
        cond["reason"] = reason
    return {"metadata": {"name": name}, "status": {"conditions": [cond]}}


def pod(name, phase="Running", ready=True, containers=None, waiting=None, deleting=False, ns="kube-system"):
    cs = containers if containers is not None else [{"name": "c", "ready": ready}]
    if waiting:
        cs = [{"name": "c", "ready": False, "state": {"waiting": {"reason": waiting}}}]
    md = {"name": name, "namespace": ns}
    if deleting:
        md["deletionTimestamp"] = "2026-12-09T10:00:00Z"
    return {"metadata": md, "status": {"phase": phase, "containerStatuses": cs,
                                       "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


def lst(*items):
    return {"items": list(items)}


# ------------------------------------------------------------------------------ nodes

def test_nodes_all_ready_passes():
    ok, lines = hg.check_nodes(lst(node("a"), node("b"), node("c")))
    assert ok and lines[-1] == "3/3 nodes Ready"


def test_nodes_one_not_ready_fails_and_names_it():
    ok, lines = hg.check_nodes(lst(node("a"), node("b", "False", "KubeletNotReady")))
    assert not ok
    assert any("node b" in l and "KubeletNotReady" in l and l.startswith("FAIL") for l in lines)
    assert lines[-1] == "1/2 nodes Ready"


def test_nodes_unknown_status_and_missing_condition_fail():
    assert not hg.check_nodes(lst(node("a", "Unknown")))[0]
    ok, lines = hg.check_nodes(lst({"metadata": {"name": "x"}, "status": {}}))
    assert not ok and "no Ready condition" in "\n".join(lines)


def test_nodes_empty_list_is_failure_not_pass():
    ok, lines = hg.check_nodes(lst())
    assert not ok and "no nodes found" in lines[0]


# ------------------------------------------------------------------------------ pods

def test_pods_all_ready_passes():
    ok, lines = hg.check_pods(lst(pod("coredns-1"), pod("etcd-1")))
    assert ok and lines[-1] == "2/2 pods ready"


def test_pods_crashloop_fails_with_reason():
    ok, lines = hg.check_pods(lst(pod("coredns-1"), pod("bad-1", ready=False, waiting="CrashLoopBackOff")))
    text = "\n".join(lines)
    assert not ok and "bad-1" in text and "CrashLoopBackOff" in text


def test_pods_pending_fails():
    ok, lines = hg.check_pods(lst(pod("coredns-1", phase="Pending", ready=False)))
    assert not ok and "phase Pending" in "\n".join(lines)


def test_pods_completed_job_pod_is_ok():
    job = {"metadata": {"name": "job-1", "namespace": "kube-system"}, "status": {"phase": "Succeeded"}}
    ok, _ = hg.check_pods(lst(pod("coredns-1"), job))
    assert ok


def test_pods_failed_phase_fails():
    failed = {"metadata": {"name": "evicted-1"}, "status": {"phase": "Failed", "reason": "Evicted"}}
    ok, lines = hg.check_pods(lst(failed))
    assert not ok and "Evicted" in "\n".join(lines)


def test_pod_ready_false_because_of_one_container():
    p = pod("multi-1", containers=[{"name": "a", "ready": True}, {"name": "b", "ready": False}], ready=False)
    ok, lines = hg.check_pods(lst(p))
    assert not ok and "container(s) not ready: b" in "\n".join(lines)


def test_pod_running_but_ready_condition_false():
    p = pod("x-1", containers=[{"name": "a", "ready": True}], ready=False)
    assert not hg.check_pods(lst(p))[0]


def test_terminating_pod_is_not_ready():
    ok, lines = hg.check_pods(lst(pod("old-1", deleting=True)))
    assert not ok and "terminating" in "\n".join(lines)


def test_pods_empty_list_is_failure_not_pass():
    ok, lines = hg.check_pods(lst())
    assert not ok and "no pods found" in lines[0]


def test_pods_required_patterns():
    pods = lst(pod("cilium-x7k2p"), pod("cilium-operator-5f7d6b8c9-r4t6y"), pod("hubble-relay-6b7c8d9f5-m3n4b"))
    req = ["^cilium-[a-z0-9]+$", "^cilium-operator-", "^hubble-relay-"]
    assert hg.check_pods(pods, req)[0]
    ok, lines = hg.check_pods(lst(pod("cilium-x7k2p"), pod("cilium-operator-5f7d6b8c9-r4t6y")), req)
    assert not ok and any("hubble-relay" in l and l.startswith("FAIL") for l in lines)
    # the operator alone does not satisfy the agent pattern
    assert not hg.check_pods(lst(pod("cilium-operator-5f7d6b8c9-r4t6y")), ["^cilium-[a-z0-9]+$"])[0]


# ------------------------------------------------------------------------------ findings

def finding(rule="image-pull-not-found", sev="high", ns="app", name="web-1"):
    return {"rule": rule, "severity": sev, "target": {"kind": "Pod", "namespace": ns, "name": name},
            "fix": "Fix the image tag."}


def test_findings_zero_passes():
    ok, lines = hg.check_findings({"findings": [], "errors": []})
    assert ok and lines == ["0 findings"]


def test_findings_one_fails_and_prints_rule_severity_target_fix():
    ok, lines = hg.check_findings({"findings": [finding()], "errors": []})
    text = "\n".join(lines)
    assert not ok
    for needle in ("rule=image-pull-not-found", "severity=high", "target=Pod app/web-1", "fix=Fix the image tag."):
        assert needle in text


def test_findings_many_all_listed():
    fs = [finding(name=f"p{i}", sev=s) for i, s in enumerate(["low", "medium", "critical"])]
    ok, lines = hg.check_findings({"findings": fs})
    assert not ok and sum(l.startswith("FINDING") for l in lines) == 3
    assert "3 finding(s)" in lines[-1]


def test_findings_low_severity_still_fails():
    assert not hg.check_findings({"findings": [finding(sev="low")]})[0]


def test_missing_findings_key_is_failure():
    with pytest.raises(hg.GateInputError):
        hg.check_findings({"provider": "kind"})
    with pytest.raises(hg.GateInputError):
        hg.check_findings({"findings": "none"})
    with pytest.raises(hg.GateInputError):
        hg.check_findings([])


def test_probe_errors_fail_the_gate_even_without_findings():
    ok, lines = hg.check_findings({"findings": [], "errors": ["rule-x: cannot list Pod: boom"]})
    assert not ok and "cannot list Pod" in "\n".join(lines)


# ------------------------------------------------------------------------------ cni

def test_detect_cni():
    ds = lambda *n: lst(*({"metadata": {"name": x}} for x in n))
    assert hg.detect_cni(ds("kindnet", "kube-proxy")) == "kindnet"
    assert hg.detect_cni(ds("cilium", "cilium-envoy")) == "cilium"
    assert hg.detect_cni(ds("kube-proxy")) == "unknown"
    assert hg.detect_cni(lst()) == "unknown"


# ------------------------------------------------------------------------------ cli

def run(*args, stdin=""):
    return subprocess.run([sys.executable, str(GATE), *args], input=stdin, capture_output=True, text=True)


def test_cli_nodes_from_stdin_and_exit_codes():
    assert run("nodes", stdin=json.dumps(lst(node("a")))).returncode == 0
    r = run("nodes", stdin=json.dumps(lst(node("a", "False"))))
    assert r.returncode == 1 and "FAIL" in r.stdout


def test_cli_reads_a_file(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps(lst(pod("a"))))
    assert run("pods", str(f)).returncode == 0
    assert run("pods", str(tmp_path / "missing.json")).returncode == 1


@pytest.mark.parametrize("cmd", ["nodes", "pods", "findings", "cni"])
def test_cli_malformed_and_empty_input_fail(cmd):
    for bad in ("{not json", "", "   "):
        r = run(cmd, stdin=bad)
        assert r.returncode == 1 and "FAIL" in r.stdout


def test_cli_findings_wrong_shape_fails():
    r = run("findings", stdin=json.dumps({"provider": "kind"}))
    assert r.returncode == 1 and "no 'findings' array" in r.stdout


def test_cli_findings_zero_and_nonzero():
    assert run("findings", stdin=json.dumps({"findings": []})).returncode == 0
    r = run("findings", stdin=json.dumps({"findings": [finding()]}))
    assert r.returncode == 1 and "image-pull-not-found" in r.stdout


def test_cli_pods_require_option():
    doc = json.dumps(lst(pod("coredns-1")))
    assert run("pods", "--require", "^coredns-", stdin=doc).returncode == 0
    assert run("pods", "--require", "^hubble-", stdin=doc).returncode == 1


def test_cli_cni_prints_name():
    r = run("cni", stdin=json.dumps(lst({"metadata": {"name": "cilium"}})))
    assert r.returncode == 0 and r.stdout.strip() == "cilium"


def test_cli_usage_errors_exit_2():
    assert run().returncode == 2
    assert run("bogus").returncode == 2
    assert run("nodes", "--require").returncode == 2
    assert run("nodes", "--require", "x", stdin="{}").returncode == 2
    assert run("nodes", "a.json", "b.json").returncode == 2
