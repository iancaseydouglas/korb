"""Fetch actions (get, list, events, logs) behind a small backend interface.

Backends implement the primitive operations against some data source. The fixed
actions are registered in ACTIONS; adding exec/dns/http/tls later means adding a
backend method and one registry entry, with no change to probes or diagnose.
"""
from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Mapping

from .errors import KorbError

_SECRET_NAME_RE = re.compile(r"(pass|secret|token|key|credential|auth)", re.I)
MASK = "***REDACTED***"


class BackendError(KorbError):
    """The cluster (or fixture) could not be read."""


class NotFound(BackendError):
    """The requested object does not exist (the `get` action yields {} for this)."""


def split_resource(resource: str) -> tuple[str, str]:
    """'apps/v1/Deployment' -> ('apps/v1', 'Deployment'); 'v1/Pod' -> ('v1', 'Pod')."""
    api_version, _, kind = resource.rpartition("/")
    if not api_version or not kind:
        raise BackendError(f"resource '{resource}' must look like 'v1/Pod' or 'apps/v1/Deployment'")
    return api_version, kind


def redact(obj: Any) -> Any:
    """Return a copy with secret material masked and noisy bookkeeping removed.

    Secret objects lose data/stringData values; container env values whose name looks
    like a credential are masked; managedFields and last-applied annotations are dropped.
    """
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out: dict[str, Any] = {}
    is_secret = obj.get("kind") == "Secret"
    for k, v in obj.items():
        if k == "managedFields":
            continue
        if is_secret and k in ("data", "stringData") and isinstance(v, dict):
            out[k] = {name: MASK for name in v}
        elif k == "annotations" and isinstance(v, dict):
            out[k] = {a: b for a, b in v.items() if a != "kubectl.kubernetes.io/last-applied-configuration"}
        else:
            out[k] = redact(v)
    if "name" in out and "value" in out and isinstance(out["value"], str) \
            and isinstance(out["name"], str) and _SECRET_NAME_RE.search(out["name"]):
        out["value"] = MASK
    return out


class Backend(ABC):
    """Read-only access to a cluster's data."""

    @abstractmethod
    def get(self, resource: str, namespace: str | None, name: str) -> dict[str, Any]: ...

    @abstractmethod
    def list(self, resource: str, namespace: str | None = None, label_selector: str = "",
             field_selector: str = "") -> list[dict[str, Any]]: ...

    @abstractmethod
    def events(self, namespace: str | None, name: str | None = None) -> list[dict[str, Any]]: ...

    @abstractmethod
    def logs(self, namespace: str, name: str, container: str = "", previous: bool = False,
             tail_lines: int | None = None) -> list[str]: ...

    @abstractmethod
    def server_version(self) -> str: ...

    @abstractmethod
    def resolve_kind(self, kind: str) -> str:
        """Map a bare Kind ('Pod') to a resource string ('v1/Pod'); '' if unknown."""

    @abstractmethod
    def supports(self, resource: str) -> bool: ...


# --------------------------------------------------------------------- selectors

def _parse_selector(selector: str) -> list[tuple[str, str, str]]:
    terms: list[tuple[str, str, str]] = []
    for raw in (s.strip() for s in selector.split(",") if s.strip()):
        if "!=" in raw:
            k, v = raw.split("!=", 1); terms.append((k.strip(), "!=", v.strip()))
        elif "==" in raw:
            k, v = raw.split("==", 1); terms.append((k.strip(), "=", v.strip()))
        elif "=" in raw:
            k, v = raw.split("=", 1); terms.append((k.strip(), "=", v.strip()))
        elif raw.startswith("!"):
            terms.append((raw[1:].strip(), "!exists", ""))
        else:
            terms.append((raw, "exists", ""))
    return terms


def match_labels(labels: Mapping[str, str] | None, selector: str) -> bool:
    labels = labels or {}
    for key, op, val in _parse_selector(selector):
        if op == "=" and labels.get(key) != val:
            return False
        if op == "!=" and labels.get(key) == val:
            return False
        if op == "exists" and key not in labels:
            return False
        if op == "!exists" and key in labels:
            return False
    return True


def _dig(obj: Any, dotted: str) -> Any:
    for p in dotted.split("."):
        if not isinstance(obj, dict) or p not in obj:
            return None
        obj = obj[p]
    return obj


def match_fields(obj: Mapping[str, Any], selector: str) -> bool:
    for key, op, val in _parse_selector(selector):
        actual = _dig(obj, key)
        actual = "" if actual is None else str(actual)
        if op == "=" and actual != val:
            return False
        if op == "!=" and actual == val:
            return False
    return True


# ---------------------------------------------------------------------- backends

class FakeBackend(Backend):
    """Serves objects from a JSON fixture so diagnose can run offline.

    Fixture shape::

        {"server_version": "v1.29.2",
         "objects": {"v1/Pod": [...], "v1/Node": [...], "v1/Event": [...]},
         "logs": {"<namespace>/<pod>/<container>": "line1\\nline2"}}
    """

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._objects: dict[str, list[dict[str, Any]]] = {
            res: [dict(o) for o in items] for res, items in data.get("objects", {}).items()}
        self._logs: dict[str, str] = dict(data.get("logs", {}))
        self._version = str(data.get("server_version", "v0.0.0"))

    @classmethod
    def from_file(cls, path: str | Path) -> "FakeBackend":
        try:
            return cls(json.loads(Path(path).read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise BackendError(f"cannot read fixture {path}: {exc}") from None

    def _items(self, resource: str) -> list[dict[str, Any]]:
        split_resource(resource)
        return self._objects.get(resource, [])

    def get(self, resource, namespace, name):
        for o in self._items(resource):
            md = o.get("metadata", {})
            if md.get("name") == name and (not namespace or md.get("namespace") in (None, namespace)):
                return redact(o)
        raise NotFound(f"{resource} {namespace + '/' if namespace else ''}{name} not found")

    def list(self, resource, namespace=None, label_selector="", field_selector=""):
        out = []
        for o in self._items(resource):
            md = o.get("metadata", {})
            if namespace and md.get("namespace") not in (None, namespace):
                continue
            if not match_labels(md.get("labels"), label_selector) or not match_fields(o, field_selector):
                continue
            out.append(redact(o))
        return out

    def events(self, namespace, name=None):
        out = []
        for e in self._items("v1/Event"):
            if namespace and e.get("metadata", {}).get("namespace") not in (None, namespace):
                continue
            if name and e.get("involvedObject", {}).get("name") != name:
                continue
            out.append(redact(e))
        return out

    def logs(self, namespace, name, container="", previous=False, tail_lines=None):
        key = f"{namespace}/{name}/{container}" if container else None
        text = self._logs.get(key) if key else None
        if text is None:
            prefix = f"{namespace}/{name}/"
            text = next((v for k, v in sorted(self._logs.items()) if k.startswith(prefix)), "")
        lines = text.splitlines()
        return lines[-tail_lines:] if tail_lines else lines

    def server_version(self):
        return self._version

    def resolve_kind(self, kind):
        for res in self._objects:
            if res.rpartition("/")[2] == kind:
                return res
        return ""

    def supports(self, resource):
        return resource in self._objects


class KubernetesBackend(Backend):
    """Read-only access through the official kubernetes client."""

    def __init__(self, context: str | None = None, token: str | None = None,
                 kubeconfig: str | None = None) -> None:
        from kubernetes import client, config, dynamic
        try:
            if token:
                cfg = client.Configuration()
                config.load_kube_config(config_file=kubeconfig or None, context=context or None,
                                        client_configuration=cfg)
                cfg.api_key = {"authorization": f"Bearer {token}"}
                self._api = client.ApiClient(cfg)
            else:
                self._api = config.new_client_from_config(config_file=kubeconfig or None,
                                                          context=context or None)
            self._dyn = dynamic.DynamicClient(self._api)
        except Exception as exc:  # kubeconfig / connection problems come in many types
            raise BackendError(f"cannot connect to cluster: {type(exc).__name__}: {_short(exc)}") from None
        self._client = client

    def _resource(self, resource: str):
        api_version, kind = split_resource(resource)
        try:
            return self._dyn.resources.get(api_version=api_version, kind=kind)
        except Exception as exc:
            raise BackendError(f"resource {resource} not available: {_short(exc)}") from None

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                raise NotFound(_short(exc)) from None
            raise BackendError(f"{type(exc).__name__}: {_short(exc)}") from None

    def get(self, resource, namespace, name):
        res = self._resource(resource)
        kw = {"name": name}
        if res.namespaced and namespace:
            kw["namespace"] = namespace
        return redact(self._call(res.get, **kw).to_dict())

    def list(self, resource, namespace=None, label_selector="", field_selector=""):
        res = self._resource(resource)
        kw: dict[str, Any] = {}
        if res.namespaced and namespace:
            kw["namespace"] = namespace
        if label_selector:
            kw["label_selector"] = label_selector
        if field_selector:
            kw["field_selector"] = field_selector
        return [redact(i) for i in self._call(res.get, **kw).to_dict().get("items", [])]

    def events(self, namespace, name=None):
        sel = f"involvedObject.name={name}" if name else ""
        return self.list("v1/Event", namespace, field_selector=sel)

    def logs(self, namespace, name, container="", previous=False, tail_lines=None):
        kw: dict[str, Any] = {"previous": previous}
        if container:
            kw["container"] = container
        if tail_lines:
            kw["tail_lines"] = tail_lines
        text = self._call(self._client.CoreV1Api(self._api).read_namespaced_pod_log, name, namespace, **kw)
        return str(text).splitlines()

    def server_version(self):
        return self._call(self._client.VersionApi(self._api).get_code).git_version

    def resolve_kind(self, kind):
        try:
            found = self._dyn.resources.search(kind=kind)
        except Exception:
            return ""
        for r in found:
            if getattr(r, "subresource", None):
                continue
            return f"{r.group_version}/{r.kind}"
        return ""

    def supports(self, resource):
        try:
            self._resource(resource)
            return True
        except BackendError:
            return False


def _short(exc: Exception) -> str:
    reason = getattr(exc, "reason", None) or str(exc)
    return str(reason).splitlines()[0][:200] if str(reason) else type(exc).__name__


# ---------------------------------------------------------------------- registry

BACKENDS: dict[str, Callable[..., Backend]] = {
    "kubernetes": KubernetesBackend,
    "fake": lambda fixture: FakeBackend.from_file(fixture),
}


def make_backend(name: str, **kwargs: Any) -> Backend:
    if name not in BACKENDS:
        raise BackendError(f"unknown backend '{name}' (known: {', '.join(sorted(BACKENDS))})")
    return BACKENDS[name](**kwargs)


def _need(spec: Mapping[str, Any], key: str, action: str) -> str:
    if not spec.get(key):
        raise BackendError(f"fetch action '{action}' requires '{key}'")
    return str(spec[key])


def _get(b: Backend, s: Mapping[str, Any]) -> Any:
    try:
        return b.get(_need(s, "resource", "get"), s.get("namespace") or None, _need(s, "name", "get"))
    except NotFound:
        return {}


def _list(b: Backend, s: Mapping[str, Any]) -> Any:
    return b.list(_need(s, "resource", "list"), s.get("namespace") or None,
                  s.get("label_selector", ""), s.get("field_selector", ""))


def _events(b: Backend, s: Mapping[str, Any]) -> Any:
    return b.events(s.get("namespace") or None, s.get("name") or None)


def _logs(b: Backend, s: Mapping[str, Any]) -> Any:
    return b.logs(_need(s, "namespace", "logs"), _need(s, "name", "logs"), s.get("container", ""),
                  bool(s.get("previous", False)), s.get("tail_lines"))


# action name -> implementation. exec, dns, http and tls register here later.
ACTIONS: dict[str, Callable[[Backend, Mapping[str, Any]], Any]] = {
    "get": _get, "list": _list, "events": _events, "logs": _logs,
}


def run_fetch(backend: Backend, spec: Mapping[str, Any]) -> Any:
    """Run one (already template-rendered) fetch spec and return plain JSON data."""
    action = spec.get("action")
    if action not in ACTIONS:
        raise BackendError(f"unknown fetch action '{action}'")
    return ACTIONS[action](backend, spec)
