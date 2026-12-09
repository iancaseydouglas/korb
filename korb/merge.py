"""Priority merge of rule/probe partials with per-field array strategies and provenance."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ValidationError, display_path
from .loader import Row


@dataclass(frozen=True)
class Source:
    """Where a field value came from."""
    layer: str
    file: Path
    line: int

    def __str__(self) -> str:
        return f"{self.layer} ({self.file}:{self.line})"


@dataclass
class Merged:
    id: str
    data: dict[str, Any]
    origin: Source                       # first row that mentioned this id
    trace: dict[str, list[Source]] = field(default_factory=dict)


@dataclass(frozen=True)
class LayerRows:
    name: str
    priority: int
    rows: list[Row]


def strategy_for(schema: dict[str, Any], parts: list[str]) -> str:
    """Array strategy declared as x-merge in the schema at ``parts`` (default: replace)."""
    node: Any = schema
    for p in parts:
        node = node.get("properties", {}).get(p) if isinstance(node, dict) else None
        if node is None:
            return "replace"
    return node.get("x-merge", "replace")


def _leaves(value: Any, path: str) -> list[str]:
    if isinstance(value, dict) and value:
        return [leaf for k, v in value.items() for leaf in _leaves(v, f"{path}.{k}")]
    return [path]


def _drop_trace(trace: dict[str, list[Source]], path: str) -> None:
    for k in [k for k in trace if k == path or k.startswith(path + ".")]:
        del trace[k]


def _overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def _merge_into(base: dict[str, Any], over: dict[str, Any], prefix: str, schema: dict[str, Any],
                trace: dict[str, list[Source]], src: Source) -> None:
    for key, val in over.items():
        path = f"{prefix}{key}"
        parts = path.split(".")
        if val is None:                                   # null deletes the field
            base.pop(key, None)
            _drop_trace(trace, path)
        elif isinstance(val, dict) and isinstance(base.get(key), dict):
            _merge_into(base[key], val, path + ".", schema, trace, src)
        elif isinstance(val, list) and isinstance(base.get(key), list) \
                and strategy_for(schema, parts) == "union":
            for item in val:
                if item not in base[key]:
                    base[key].append(copy.deepcopy(item))
            trace.setdefault(path, []).append(src)
        else:                                             # scalar / replace / new object
            _drop_trace(trace, path)
            base[key] = _strip_nulls_deep(copy.deepcopy(val))
            for leaf in _leaves(base[key], path):
                trace[leaf] = [src]


def _strip_nulls_deep(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _strip_nulls_deep(x) for k, x in v.items() if x is not None}
    return v


def merge_layers(layers: list[LayerRows], schema: dict[str, Any], noun: str = "rule") -> dict[str, Merged]:
    """Merge rows by id, ascending priority so higher priority wins.

    Raises ValidationError when two different layers of the same priority set the same
    field of the same id.
    """
    merged: dict[str, Merged] = {}
    setters: dict[str, list[tuple[int, str, str, Source]]] = {}
    for layer in sorted(layers, key=lambda l: (l.priority, l.name)):
        for row in layer.rows:
            data = row.data
            rid = data["id"]
            src = Source(layer.name, row.file, row.line)
            body = {k: v for k, v in data.items() if k not in ("id", "schema_version")}
            for fld in {leaf for k, v in body.items() for leaf in _leaves(v, k)}:
                for prio, lname, other, osrc in setters.get(rid, []):
                    if prio == layer.priority and lname != layer.name and _overlap(fld, other):
                        raise ValidationError(
                            row.file, row.line, fld,
                            f"priority conflict: {noun} '{rid}' field is also set by layer "
                            f"'{lname}' at the same priority {prio} ({display_path(osrc.file)}:{osrc.line})")
            for k in body:
                for leaf in _leaves(body[k], k):
                    setters.setdefault(rid, []).append((layer.priority, layer.name, leaf, src))
            m = merged.get(rid)
            if m is None:
                m = merged[rid] = Merged(rid, {"id": rid}, src)
            _merge_into(m.data, body, "", schema, m.trace, src)
    return merged
