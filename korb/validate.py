"""Whole-config validation. Stops at the first error: file:line: field: message."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from celpy import CELParseError, Environment

from . import config as cfg
from .cache import ValidationCache, schemas_fingerprint, sha256_text
from .errors import ValidationError, display_path
from .loader import Row, load_dir
from .merge import LayerRows, Merged, merge_layers
from .schemas import SCHEMA_DIR, load_schema, locate, raise_first, read_json_file, strip_nulls


@dataclass
class ValidationResult:
    config: cfg.Config
    layers: list[cfg.Layer]
    rules: dict[str, Merged]
    probes: dict[str, Merged]
    checked: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)


def _check_rows(kind: str, path: Path, rows: list[Row], text: str, cache: ValidationCache) -> None:
    digest = sha256_text(text)
    if cache.hit(kind, path, digest):
        return
    for row in rows:
        if not isinstance(row.data, dict):
            raise ValidationError(path, row.line, "$", "each line must be a JSON object")
        raise_first(kind, strip_nulls(row.data), path, lambda e, r=row: r.line)
    cache.record(kind, path, digest)


def _load_layer_rows(layer: cfg.Layer, kind: str, directory: Path | None,
                     cache: ValidationCache) -> LayerRows:
    rows: list[Row] = []
    first: dict[str, Row] = {}
    for path, file_rows, text in (load_dir(directory) if directory else []):
        _check_rows(kind, path, file_rows, text, cache)
        for row in file_rows:
            rid = row.data["id"]
            if rid in first:
                prev = first[rid]
                raise ValidationError(path, row.line, "id",
                                      f"duplicate id '{rid}' in layer '{layer.name}' "
                                      f"(first defined at {display_path(prev.file)}:{prev.line})")
            first[rid] = row
            rows.append(row)
    return LayerRows(layer.name, layer.priority, rows)


def _check_directory_files(config: cfg.Config, cache: ValidationCache) -> None:
    for directory, kind in ((config.values_dir, "values"), (config.secrets_dir, "secrets")):
        if directory is None:
            continue
        for p in sorted(directory.glob("*.json")):
            text, data = read_json_file(p)
            if not isinstance(data, dict):
                raise ValidationError(p, 1, "$", "must be a JSON object")
            digest = sha256_text(text)
            if cache.hit(kind, p, digest):
                continue
            raise_first(kind, data, p, lambda e, t=text: locate(t, e.parts))
            cache.record(kind, p, digest)


def _require_after_merge(items: dict[str, Merged], schema: dict[str, Any], noun: str) -> None:
    nested = schema.get("x-required-in-objects-after-merge", {})
    for m in items.values():
        if m.data.get("enabled") is False:
            continue
        for name in schema.get("x-required-after-merge", []):
            if name not in m.data:
                raise ValidationError(m.origin.file, m.origin.line, name,
                                      f"is required (no layer defines it for {noun} '{m.id}')")
        for obj, names in nested.items():
            for name in names:
                if obj in m.data and name not in m.data[obj]:
                    src = (m.trace.get(f"{obj}.{next(iter(m.data[obj]), '')}") or [m.origin])[0]
                    raise ValidationError(src.file, src.line, f"{obj}.{name}",
                                          f"is required (no layer defines it for {noun} '{m.id}')")


def _where(m: Merged, path: str) -> tuple[Path, int]:
    srcs = m.trace.get(path)
    s = srcs[-1] if srcs else m.origin
    return s.file, s.line


def _check_references(rules: dict[str, Merged], probes: dict[str, Merged]) -> None:
    for m in rules.values():
        if m.data.get("enabled") is False:
            continue
        probe = m.data.get("match", {}).get("probe", "")
        if probe and probe not in probes:
            f, ln = _where(m, "match.probe")
            raise ValidationError(f, ln, "match.probe", f"unknown probe '{probe}'")
        for i, name in enumerate(m.data.get("confirm", [])):
            if name not in probes:
                f, ln = _where(m, "confirm")
                raise ValidationError(f, ln, f"confirm[{i}]", f"unknown probe '{name}'")


def _check_cel(probes: dict[str, Merged]) -> None:
    env = Environment()
    for m in probes.values():
        expr = m.data["expr"]
        try:
            env.compile(expr)
        except CELParseError as exc:
            f, ln = _where(m, "expr")
            col = getattr(exc, "column", None)
            where = f" at column {col}" if col else ""
            raise ValidationError(f, ln, "expr", f"CEL syntax error{where} in: {expr}") from None


def validate(config_path: Path, use_cache: bool = True) -> ValidationResult:
    """Run every check in order; raises ValidationError on the first failure."""
    config = cfg.load_config(Path(config_path).resolve())
    cache = ValidationCache(config.cache_dir, schemas_fingerprint(SCHEMA_DIR), use_cache)
    try:
        layers = cfg.load_layers(config, cache)
        _check_directory_files(config, cache)
        rule_rows = [_load_layer_rows(l, "rule", l.rules_dir, cache) for l in layers]
        probe_rows = [_load_layer_rows(l, "probe", l.probes_dir, cache) for l in layers]
        rules = merge_layers(rule_rows, load_schema("rule"), "rule")
        probes = merge_layers(probe_rows, load_schema("probe"), "probe")
        _require_after_merge(probes, load_schema("probe"), "probe")
        _require_after_merge(rules, load_schema("rule"), "rule")
        _check_references(rules, probes)
        _check_cel(probes)
        config.layers = layers
    finally:
        if cache.enabled:
            cache.save()
    return ValidationResult(config, layers, rules, probes, cache.checked, cache.skipped)
