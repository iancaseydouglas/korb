"""Recording stand-ins for kubectl, kind, docker, cilium, curl, pip and korb.

The stubs share one JSON state file (KORB_STUB_STATE) and append every call to one log
(KORB_STUB_LOG), so tests can assert what the scripts did, in what order. Nothing here talks
to a real cluster or the network. Knobs in the state file make the cluster misbehave.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

NODES = ["korb-poc-control-plane", "korb-poc-worker", "korb-poc-worker2"]


def _state() -> dict:
    return json.loads(Path(os.environ["KORB_STUB_STATE"]).read_text())


def _save(state: dict) -> None:
    Path(os.environ["KORB_STUB_STATE"]).write_text(json.dumps(state))


def _log(line: str) -> None:
    with open(os.environ["KORB_STUB_LOG"], "a") as fh:
        fh.write(line + "\n")


def initial_state(**knobs) -> dict:
    state = {
        "clusters": [], "cni": None, "hubble": False,
        "baseline_applied": False, "baseline_ready": True,
        "broken": {}, "leftover_finding": False,
        # knobs
        "nodes_not_ready": [], "kube_system": "ok", "force_findings": [],
        "diagnose_fail": False, "diagnose_invalid_json": False, "diagnose_errors": [],
        "unhealthy_after_revert": [], "apply_break_fails": False,
        "hang_diagnose_in_scenario": False, "cilium_status_fails": False,
        "no_scenario_findings": False,
    }
    state.update(knobs)
    return state


def _pod(name, ns, ready=True, phase="Running", waiting=None):
    status = {"phase": phase,
              "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
              "containerStatuses": [{"name": "c", "ready": ready,
                                     "state": {"waiting": {"reason": waiting}} if waiting else {"running": {}}}]}
    return {"metadata": {"name": name, "namespace": ns}, "status": status}


def kube_system_pods(state: dict) -> list[dict]:
    cni, mode = state["cni"], state["kube_system"]
    pods = [_pod("etcd-korb-poc-control-plane", "kube-system"),
            _pod("coredns-668d6bf9bc-abcde", "kube-system", ready=cni in ("kindnet", "cilium"),
                 phase="Running" if cni in ("kindnet", "cilium") else "Pending")]
    if cni == "kindnet":
        pods += [_pod("kindnet-4mx8z", "kube-system"), _pod("kube-proxy-k9x2m", "kube-system")]
    if cni == "cilium":
        pods += [_pod("cilium-x7k2p", "kube-system"), _pod("cilium-envoy-q2w8e", "kube-system"),
                 _pod("cilium-operator-5f7d6b8c9-r4t6y", "kube-system")]
        if state["hubble"]:
            pods.append(_pod("hubble-relay-6b7c8d9f5-m3n4b", "kube-system"))
    pods.append({"metadata": {"name": "local-path-provisioner-init", "namespace": "kube-system"},
                 "status": {"phase": "Succeeded"}})
    if mode == "crashloop":
        pods.append(_pod("broken-addon-1", "kube-system", ready=False, waiting="CrashLoopBackOff"))
    return pods


def _finding(rule, kind, ns, name, fix="fix it"):
    return {"rule": rule, "severity": "high", "title": rule, "target": {"kind": kind, "namespace": ns, "name": name},
            "fix": fix}


# --------------------------------------------------------------------------------- tools

def kubectl(argv: list[str]) -> int:
    _log("kubectl " + " ".join(argv))
    args, ns, i = [], None, 0
    while i < len(argv):
        if argv[i] == "--context":
            i += 2
        elif argv[i] == "-n":
            ns = argv[i + 1]; i += 2
        else:
            args.append(argv[i]); i += 1
    state = _state()
    verb = args[0] if args else ""
    if verb == "apply":
        path = Path(args[args.index("-f") + 1])
        if path.name == "baseline.yaml":
            state["baseline_applied"] = True
        elif path.name == "break.yaml":
            exp = json.loads((path.parent / "expected.json").read_text())
            state["broken"][exp["namespace"]] = exp
            if state["apply_break_fails"]:
                _save(state)
                print("error: apply failed", file=sys.stderr)
                return 1
        _save(state)
        return 0
    if verb == "delete" and args[1] == "namespace":
        name = args[2]
        if name in state["broken"]:
            del state["broken"][name]
            if name in state["unhealthy_after_revert"]:
                state["leftover_finding"] = True
        _save(state)
        return 0
    if verb == "get" and args[1] == "nodes":
        items = []
        for n in NODES:
            ready = state["cni"] in ("kindnet", "cilium") and n not in state["nodes_not_ready"]
            items.append({"metadata": {"name": n}, "status": {"conditions": [
                {"type": "Ready", "status": "True" if ready else "False", "reason": "KubeletReady" if ready else "KubeletNotReady"}]}})
        print(json.dumps({"items": items}))
        return 0
    if verb == "get" and args[1] == "pods" and ns == "kube-system":
        print(json.dumps({"items": kube_system_pods(state)}))
        return 0
    if verb == "get" and args[1] == "daemonsets":
        names = {"kindnet": ["kindnet", "kube-proxy"], "cilium": ["cilium", "cilium-envoy"]}.get(state["cni"], [])
        print(json.dumps({"items": [{"metadata": {"name": n}} for n in names]}))
        return 0
    if verb == "get" and args[1] == "daemonset" and args[2] == "cilium":
        return 0 if state["cni"] == "cilium" else 1
    if verb == "get" and args[1] == "deployment" and args[2] == "hubble-relay":
        return 0 if state["hubble"] else 1
    if verb == "wait":
        if state["cni"] not in ("kindnet", "cilium"):
            print("error: timed out waiting for nodes to be Ready (no CNI installed)", file=sys.stderr)
            return 1
        return 0
    if verb == "rollout":
        ok = state["baseline_applied"] and state["baseline_ready"]
        if not ok:
            print("error: deployment baseline-web exceeded its progress deadline", file=sys.stderr)
        return 0 if ok else 1
    return 0


def kind(argv: list[str]) -> int:
    _log("kind " + " ".join(argv))
    state = _state()
    if argv[:2] == ["get", "clusters"]:
        print("\n".join(state["clusters"]))
    elif argv[:2] == ["create", "cluster"]:
        name = argv[argv.index("--name") + 1]
        cfg = Path(argv[argv.index("--config") + 1]).read_text()
        state["clusters"].append(name)
        state["cni"] = "none" if "disableDefaultCNI: true" in cfg else "kindnet"
    elif argv[:2] == ["delete", "cluster"]:
        state["clusters"].remove(argv[argv.index("--name") + 1])
        state["cni"], state["hubble"] = None, False
    _save(state)
    return 0


def cilium(argv: list[str]) -> int:
    _log("cilium " + " ".join(argv))
    state = _state()
    if argv[0] == "install":
        state["cni"] = "cilium"
    elif argv[0] == "status":
        if state["cni"] != "cilium" or state["cilium_status_fails"]:
            print("cilium status: not ready", file=sys.stderr)
            return 1
    elif argv[:2] == ["hubble", "enable"]:
        state["hubble"] = True
    _save(state)
    return 0


def docker(argv: list[str]) -> int:
    _log("docker " + " ".join(argv))
    return 0


def pip(argv: list[str]) -> int:
    _log("pip " + " ".join(argv))
    return 0


def curl(argv: list[str]) -> int:
    _log("curl " + " ".join(argv))
    print("curl stub: no downloads are allowed in this test", file=sys.stderr)
    return 98


def guard(argv: list[str], name: str = "guard") -> int:
    _log(f"GUARD {name} " + " ".join(argv))
    print(f"{name}: blocked by the test guard", file=sys.stderr)
    return 99


def korb(argv: list[str]) -> int:
    state = _state()
    if argv[0] == "validate":
        _log("korb " + " ".join(argv))
        return 0
    namespace = argv[argv.index("--namespace") + 1] if "--namespace" in argv else None
    findings = []
    for ns, exp in state["broken"].items():
        if (namespace and ns != namespace) or state["no_scenario_findings"]:
            continue
        t = exp["target"]
        findings.append(_finding(exp["rule_id"], t["kind"], ns, t.get("name") or t["name_prefix"] + "x7k2p"))
    if state["leftover_finding"] and not namespace:
        findings.append(_finding("leftover-finding", "Pod", "korb-leftover", "stuck"))
    if not namespace:
        findings += state["force_findings"]
    _log("korb " + " ".join(argv) + f" [findings={len(findings)}]")
    if state["hang_diagnose_in_scenario"] and namespace and state["broken"]:
        time.sleep(60)
    if state["diagnose_fail"]:
        print("korb: cannot reach the cluster", file=sys.stderr)
        return 3
    if state["diagnose_invalid_json"]:
        print("this is not json")
        return 0
    print(json.dumps({"provider": "kind", "k8s_version": "v1.32.2", "findings": findings,
                      "errors": state["diagnose_errors"]}))
    return 0


def fakecurl(argv: list[str]) -> int:
    """curl that serves URLs from a JSON map {url: {"file": path} | {"text": str}}; 404-like (22) otherwise."""
    mapping = json.loads(Path(os.environ["KORB_FAKE_CURL_MAP"]).read_text())
    out = url = None
    i = 0
    while i < len(argv):
        if argv[i] == "-o":
            out = argv[i + 1]; i += 2
        elif argv[i].startswith("-"):
            i += 1
        else:
            url = argv[i]; i += 1
    _log(f"curl {url}")
    entry = mapping.get(url)
    if entry is None:
        print(f"curl: (22) The requested URL returned error: 404 ({url})", file=sys.stderr)
        return 22
    data = Path(entry["file"]).read_bytes() if "file" in entry else entry["text"].encode()
    if out:
        Path(out).write_bytes(data)
    else:
        sys.stdout.buffer.write(data)
    return 0


def uname(argv: list[str]) -> int:
    print(os.environ.get("KORB_FAKE_UNAME_M", "x86_64"))
    return 0


TOOLS = {"fakecurl": fakecurl, "uname": uname, "kubectl": kubectl, "kind": kind, "cilium": cilium, "docker": docker, "pip": pip,
         "curl": curl, "korb": korb}


def main(tool: str) -> int:
    if tool in ("sudo", "apt", "apt-get", "dnf", "snap"):
        return guard(sys.argv[1:], tool)
    return TOOLS[tool](sys.argv[1:])
