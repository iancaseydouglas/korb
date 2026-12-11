"""Run merged rules against a cluster backend and produce findings."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from . import cel_eval
from .fetch import Backend, BackendError, redact, run_fetch
from .merge import Merged

PROVIDERS = ("kind", "capd", "eks", "aks", "gke", "generic")
_VERSION_RE = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def parse_version(text: str) -> tuple[int, ...]:
    """'v1.29.4-eks-abc' -> (1, 29, 4); '1.25' -> (1, 25). Raises ValueError if unparseable."""
    m = _VERSION_RE.match(text.strip())
    if not m:
        raise ValueError(f"cannot parse version '{text}'")
    return tuple(int(g) for g in m.groups() if g is not None)


def detect_provider(nodes: Iterable[Mapping[str, Any]], override: str = "") -> str:
    """kind/capd/eks/aks/gke/generic from node providerID and labels; values file may override."""
    if override:
        return override
    for node in nodes:
        pid = str(node.get("spec", {}).get("providerID", ""))
        labels = node.get("metadata", {}).get("labels", {}) or {}
        if pid.startswith("kind://") or "io.x-k8s.kind.cluster" in labels:
            return "kind"
        if pid.startswith("docker://"):
            return "capd"
        if pid.startswith("aws://") or any(k.startswith("eks.amazonaws.com/") for k in labels):
            return "eks"
        if pid.startswith("azure://") or any(k.startswith("kubernetes.azure.com/") for k in labels):
            return "aks"
        if pid.startswith("gce://") or any(k.startswith("cloud.google.com/gke-") for k in labels):
            return "gke"
    return "generic"


@dataclass
class Finding:
    rule_id: str
    severity: str
    title: str
    target: dict[str, str]
    explanation: str
    fix: str
    evidence: dict[str, Any]
    refs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule_id, "severity": self.severity, "title": self.title,
                "target": self.target, "explanation": self.explanation, "fix": self.fix,
                "evidence": self.evidence, "refs": self.refs}


@dataclass
class DiagnoseResult:
    provider: str
    k8s_version: str
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "k8s_version": self.k8s_version,
                "findings": [f.to_dict() for f in self.findings], "errors": self.errors}


def rule_applies(rule: Mapping[str, Any], provider: str, version: tuple[int, ...],
                 backend: Backend, addons: Iterable[str]) -> bool:
    """enabled + scope.providers / k8s_min / k8s_max / requires."""
    if rule.get("enabled", True) is False:
        return False
    scope = rule.get("scope", {})
    providers = scope.get("providers", [])
    if providers and provider not in providers:
        return False
    for key, below in (("k8s_min", True), ("k8s_max", False)):
        bound = scope.get(key, "")
        if not bound:
            continue
        want = parse_version(bound)
        have = version[:len(want)]
        if (have < want) if below else (have > want):
            return False
    addons = set(addons)
    for req in scope.get("requires", []):
        if req not in addons and not ("/" in req and backend.supports(req)):
            return False
    return True


def _kind_resource(backend: Backend, kind: str) -> str:
    return kind if "/" in kind else backend.resolve_kind(kind)


def _ref(obj: Mapping[str, Any], kind: str) -> dict[str, str]:
    md = obj.get("metadata", {})
    return {"kind": kind, "namespace": md.get("namespace", ""), "name": md.get("name", "")}


class _Prober:
    """Evaluates probes for a target, memoising fetches within one run."""

    def __init__(self, backend: Backend, probes: Mapping[str, Merged]) -> None:
        self.backend, self.probes = backend, probes
        self._fetch_cache: dict[str, Any] = {}

    def run(self, probe_id: str, target: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        probe = self.probes[probe_id].data
        fetched: dict[str, Any] = {}
        for spec in probe.get("fetch", []):
            rendered = cel_eval.render_params(spec, target)
            key = json.dumps(rendered, sort_keys=True)
            if key not in self._fetch_cache:
                self._fetch_cache[key] = run_fetch(self.backend, rendered)
            fetched[spec["as"]] = self._fetch_cache[key]
        ok = cel_eval.evaluate(probe["expr"], target, fetched)
        scope = {"target": target, **fetched}
        evidence = {name: scope[name] for name in probe.get("evidence", []) if name in scope}
        return ok, evidence


def diagnose(backend: Backend, rules: Mapping[str, Merged], probes: Mapping[str, Merged],
             values: Mapping[str, Any] | None = None, namespace: str | None = None) -> DiagnoseResult:
    values = values or {}
    try:
        nodes = backend.list("v1/Node")
    except BackendError:
        nodes = []
    provider = detect_provider(nodes, values.get("provider", ""))
    version_text = backend.server_version()
    try:
        version = parse_version(version_text)
    except ValueError:
        version = ()
    result = DiagnoseResult(provider, version_text)
    prober = _Prober(backend, probes)
    candidates: dict[str, list[dict[str, Any]]] = {}

    for rule_id in sorted(rules):
        rule = rules[rule_id].data
        if not rule_applies(rule, provider, version, backend, values.get("expected_addons", [])):
            continue
        kind = rule["match"]["kind"]
        if kind not in candidates:
            resource = _kind_resource(backend, kind)
            try:
                candidates[kind] = backend.list(resource, namespace) if resource else []
            except BackendError as exc:
                candidates[kind] = []
                result.errors.append(f"{rule_id}: cannot list {kind}: {exc}")
        for obj in candidates[kind]:
            obj = {**obj, "kind": obj.get("kind", kind)}
            target = _ref(obj, kind)
            evidence: dict[str, Any] = {}
            try:
                matched = True
                for pid in ([rule["match"]["probe"]] if rule["match"].get("probe") else []) \
                        + list(rule.get("confirm", [])):
                    ok, ev = prober.run(pid, obj)
                    if not ok:
                        matched = False
                        break
                    evidence[pid] = ev
            except (cel_eval.CelError, cel_eval.TemplateError, BackendError) as exc:
                result.errors.append(f"{rule_id} on {target['kind']} "
                                     f"{target['namespace']}/{target['name']}: {exc}")
                continue
            if matched:
                result.findings.append(Finding(
                    rule_id, rule.get("severity", "medium"), rule["title"], target,
                    rule["explain"], rule["fix"], redact(evidence), list(rule.get("refs", []))))
    result.findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.rule_id,
                                        f.target["namespace"], f.target["name"]))
    return result


def scrub(text: str, secret_values: Iterable[str]) -> str:
    """Remove any resolved secret value from output text."""
    for v in secret_values:
        if v and len(v) >= 4:
            text = text.replace(v, "***")
    return text


def format_findings(result: DiagnoseResult) -> str:
    lines = [f"provider: {result.provider}   kubernetes: {result.k8s_version}"]
    if not result.findings:
        lines.append("No findings.")
    for f in result.findings:
        t = f.target
        where = f"{t['kind']} {t['namespace'] + '/' if t['namespace'] else ''}{t['name']}"
        lines += ["", f"[{f.severity.upper()}] {f.title}  ({f.rule_id})", f"  target:  {where}",
                  f"  cause:   {f.explanation}", f"  fix:     {f.fix}", "  evidence:"]
        for pid, ev in f.evidence.items():
            for name, val in ev.items():
                text = json.dumps(val, sort_keys=True)
                lines.append(f"    {pid}.{name}: " + (text if len(text) <= 300 else text[:297] + "..."))
    if result.errors:
        lines += ["", f"{len(result.errors)} probe error(s):"] + [f"  {e}" for e in result.errors]
    return "\n".join(lines)
