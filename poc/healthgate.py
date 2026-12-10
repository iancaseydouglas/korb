#!/usr/bin/env python3
"""Health-gate decisions for the korb POC (stdlib only).

Reads JSON from a file argument or stdin and prints a human-readable report.

  healthgate.py nodes    [FILE]                         kubectl get nodes -o json
  healthgate.py pods     [FILE] [--require REGEX]...    kubectl get pods -n kube-system -o json
  healthgate.py findings [FILE]                         korb diagnose --json
  healthgate.py cni      [FILE]                         kubectl -n kube-system get ds -o json

Exit codes: 0 = pass, 1 = fail (including malformed or incomplete input; an empty list is a
failure, never a pass), 2 = usage error. `cni` prints kindnet, cilium or unknown and exits 0
unless the input is malformed.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any, Callable

PASS, FAIL, USAGE = 0, 1, 2


class GateInputError(Exception):
    """The input is not usable JSON of the expected shape."""


def load_json(text: str) -> Any:
    if not text.strip():
        raise GateInputError("empty input (expected JSON)")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise GateInputError(f"malformed JSON: {exc}") from None


def items_of(doc: Any, what: str) -> list[dict[str, Any]]:
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        raise GateInputError(f"expected a Kubernetes list with an 'items' array for {what}")
    return [i for i in doc["items"] if isinstance(i, dict)]


def _cond(obj: dict[str, Any], ctype: str) -> dict[str, Any] | None:
    for c in (obj.get("status") or {}).get("conditions") or []:
        if isinstance(c, dict) and c.get("type") == ctype:
            return c
    return None


# ----------------------------------------------------------------------------- nodes

def check_nodes(doc: Any) -> tuple[bool, list[str]]:
    nodes = items_of(doc, "nodes")
    if not nodes:
        return False, ["no nodes found: the cluster has no nodes (or kubectl points at the wrong cluster)"]
    lines, bad = [], 0
    for n in nodes:
        name = (n.get("metadata") or {}).get("name", "?")
        ready = _cond(n, "Ready")
        if ready is not None and ready.get("status") == "True":
            lines.append(f"ok    node {name}: Ready")
        else:
            bad += 1
            why = "no Ready condition reported" if ready is None else \
                "Ready=%s%s" % (ready.get("status"), f" ({ready['reason']})" if ready.get("reason") else "")
            lines.append(f"FAIL  node {name}: not Ready: {why}")
    return bad == 0, lines + [f"{len(nodes) - bad}/{len(nodes)} nodes Ready"]


# ----------------------------------------------------------------------------- pods

def _pod_problem(pod: dict[str, Any]) -> str | None:
    """None when the pod is acceptable, otherwise a short reason."""
    status = pod.get("status") or {}
    phase = status.get("phase", "Unknown")
    if phase == "Succeeded":
        return None                                   # Completed job pods are fine
    if phase == "Failed":
        return "phase Failed" + (f" ({status['reason']})" if status.get("reason") else "")
    waiting = []
    for cs in (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or []):
        w = (cs.get("state") or {}).get("waiting") or {}
        if w.get("reason"):
            waiting.append(f"{cs.get('name', '?')}: {w['reason']}")
    if phase != "Running":
        return f"phase {phase}" + (f" ({'; '.join(waiting)})" if waiting else "")
    if (pod.get("metadata") or {}).get("deletionTimestamp"):
        return "terminating"
    ready = _cond(pod, "Ready")
    not_ready = [cs.get("name", "?") for cs in status.get("containerStatuses") or [] if not cs.get("ready")]
    if ready is None or ready.get("status") != "True" or not_ready:
        why = "Ready condition is not True"
        if not_ready:
            why = "container(s) not ready: " + ", ".join(not_ready)
        return why + (f" ({'; '.join(waiting)})" if waiting else "")
    return None


def check_pods(doc: Any, require: list[str] | None = None) -> tuple[bool, list[str]]:
    pods = items_of(doc, "pods")
    if not pods:
        return False, ["no pods found in kube-system: the control plane add-ons are not running yet"]
    lines, bad = [], 0
    names = []
    for p in pods:
        md = p.get("metadata") or {}
        name = md.get("name", "?")
        names.append(name)
        problem = _pod_problem(p)
        if problem is None:
            lines.append(f"ok    pod {md.get('namespace', 'kube-system')}/{name}")
        else:
            bad += 1
            lines.append(f"FAIL  pod {md.get('namespace', 'kube-system')}/{name}: {problem}")
    for pattern in require or []:
        if not any(re.search(pattern, n) for n in names):
            bad += 1
            lines.append(f"FAIL  required pod matching /{pattern}/ not found in kube-system")
    return bad == 0, lines + [f"{len(pods) - sum(1 for l in lines if l.startswith('FAIL  pod '))}/{len(pods)} pods ready"]


# ----------------------------------------------------------------------------- findings

def check_findings(doc: Any) -> tuple[bool, list[str]]:
    if not isinstance(doc, dict) or not isinstance(doc.get("findings"), list):
        raise GateInputError("diagnose output has no 'findings' array")
    findings = doc["findings"]
    errors = doc.get("errors") or []
    lines: list[str] = []
    for f in findings:
        f = f if isinstance(f, dict) else {}
        t = f.get("target") or {}
        where = "%s %s/%s" % (t.get("kind", "?"), t.get("namespace") or "-", t.get("name", "?"))
        lines.append("FINDING rule=%s severity=%s target=%s fix=%s" % (
            f.get("rule", "?"), f.get("severity", "?"), where, f.get("fix", "")))
    for e in errors:
        lines.append(f"ERROR diagnose could not evaluate a rule: {e}")
    if findings or errors:
        return False, lines + [f"{len(findings)} finding(s), {len(errors)} probe error(s); a healthy cluster must have none"]
    return True, ["0 findings"]


# ----------------------------------------------------------------------------- cni

def detect_cni(doc: Any) -> str:
    names = {(i.get("metadata") or {}).get("name", "") for i in items_of(doc, "daemonsets")}
    if "cilium" in names:
        return "cilium"
    if any(n == "kindnet" or n.startswith("kindnet") for n in names):
        return "kindnet"
    return "unknown"


# ----------------------------------------------------------------------------- cli

def _read(path: str | None) -> str:
    if path is None or path == "-":
        return sys.stdin.read()
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError as exc:
        raise GateInputError(f"cannot read {path}: {exc}") from None


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("nodes", "pods", "findings", "cni"):
        print("usage: healthgate.py nodes|pods|findings|cni [FILE] [--require REGEX]...", file=sys.stderr)
        return USAGE
    cmd, rest = argv[0], argv[1:]
    path: str | None = None
    require: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] == "--require":
            if i + 1 >= len(rest) or cmd != "pods":
                print("usage: --require REGEX is only valid for 'pods' and needs a value", file=sys.stderr)
                return USAGE
            require.append(rest[i + 1])
            i += 2
        elif rest[i].startswith("--") or path is not None:
            print(f"usage: unexpected argument {rest[i]!r}", file=sys.stderr)
            return USAGE
        else:
            path, i = rest[i], i + 1
    try:
        doc = load_json(_read(path))
        if cmd == "cni":
            print(detect_cni(doc))
            return PASS
        checks: dict[str, Callable[[], tuple[bool, list[str]]]] = {
            "nodes": lambda: check_nodes(doc),
            "pods": lambda: check_pods(doc, require),
            "findings": lambda: check_findings(doc),
        }
        ok, lines = checks[cmd]()
    except GateInputError as exc:
        print(f"FAIL  {cmd}: {exc}")
        return FAIL
    print("\n".join(lines))
    return PASS if ok else FAIL


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
