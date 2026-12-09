"""Scaffolding: `rules new`, `probes new`, `config new`.

A placeholder is built from the JSON Schema with every field present. Required fields
without a default hold the REQUIRED marker, so an unfilled placeholder never validates.
"""
from __future__ import annotations

import copy
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from .config import Layer
from .errors import ConfigError, KorbError, ValidationError
from .schemas import load_schema, schema_errors, strip_nulls
from .validate import validate

MARKER = "<REQUIRED>"
_EMPTY = {"string": "", "array": [], "boolean": False, "integer": 0, "number": 0, "object": {}}


def _value_for(node: dict[str, Any], path: str, required: set[str]) -> Any:
    if "const" in node:
        return node["const"]
    if node.get("type") == "object" and "properties" in node:
        return {k: _value_for(v, f"{path}.{k}", required) for k, v in node["properties"].items()}
    if "default" in node:
        return copy.deepcopy(node["default"])
    if path in required:
        return [MARKER] if node.get("type") == "array" else MARKER
    if "enum" in node:
        return node["enum"][0]
    return copy.deepcopy(_EMPTY.get(node.get("type", "string"), ""))


def required_paths(kind: str) -> list[str]:
    """Dotted paths of fields that must be provided (excluding const fields like schema_version)."""
    schema = load_schema(kind)
    nested = schema.get("x-required-in-objects-after-merge", {})
    paths: list[str] = []
    for name in dict.fromkeys(schema.get("required", []) + schema.get("x-required-after-merge", [])):
        paths.append(name)
        paths += [f"{name}.{n}" for n in nested.get(name, [])]
    return [p for p in paths
            if "const" not in _node(schema, p) and _node(schema, p).get("type") != "object"]


def _node(schema: dict[str, Any], dotted: str) -> dict[str, Any]:
    node = schema
    for part in dotted.split("."):
        node = node["properties"][part]
    return node


def placeholder(kind: str) -> dict[str, Any]:
    """Placeholder row for 'rule', 'probe' or 'config' with every schema field present."""
    schema = load_schema(kind)
    required = set(required_paths(kind))
    return {k: _value_for(v, k, required) for k, v in schema["properties"].items()}


def _get(row: dict[str, Any], dotted: str) -> Any:
    for p in dotted.split("."):
        row = row[p]
    return row


def _set(row: dict[str, Any], dotted: str, value: Any) -> None:
    *head, last = dotted.split(".")
    for p in head:
        row = row[p]
    row[last] = value


# ------------------------------------------------------------------ prompting

def _is_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask(label: str, default: Any, choices: list[str] | None, tty: bool) -> str:
    shown = "" if default in (None, "", MARKER) else str(default)
    if tty:
        import questionary
        if choices:
            ans = questionary.select(label, choices=choices, default=shown or None).ask()
        else:
            ans = questionary.text(label, default=shown).ask()
        if ans is None:
            raise KorbError("aborted")
        return ans
    suffix = f" ({'/'.join(choices)})" if choices else ""
    while True:
        try:
            raw = input(f"{label}{suffix} [{shown}]: ").strip()
        except EOFError:
            raw = ""
            if not shown:
                raise KorbError(f"no value supplied for required field '{label}'") from None
            return shown
        ans = raw or shown
        if ans and (not choices or ans in choices):
            return ans
        print(f"  a value is required{' (one of ' + ', '.join(choices) + ')' if choices else ''}")


def prompt_required(kind: str, row: dict[str, Any], tty: bool | None = None) -> dict[str, Any]:
    """Ask for required fields only; schema defaults are offered as the default answer."""
    tty = _is_tty() if tty is None else tty
    schema = load_schema(kind)
    for path in required_paths(kind):
        node = _node(schema, path)
        choices = [str(c) for c in node["enum"]] if "enum" in node else None
        current = _get(row, path)
        if node.get("type") == "array":
            default = ",".join(current) if current != [MARKER] else ""
            ans = _ask(f"{path} (comma separated)", default, None, tty)
            _set(row, path, [x.strip() for x in ans.split(",") if x.strip()])
        else:
            _set(row, path, _ask(path, current, choices, tty))
    return row


# -------------------------------------------------------------------- editing

def edit_row(row: dict[str, Any], environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Write the placeholder to a temp file, open $EDITOR, and return the parsed result."""
    env = os.environ if environ is None else environ
    editor = env.get("EDITOR") or env.get("VISUAL")
    if not editor:
        raise ConfigError("--edit needs $EDITOR (or $VISUAL) to be set")
    fd, name = tempfile.mkstemp(prefix="korb-", suffix=".json")
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(row, fh, indent=2)
            fh.write("\n")
        proc = subprocess.run([*shlex.split(editor), name], env=dict(env), check=False)
        if proc.returncode != 0:
            raise KorbError(f"editor exited with status {proc.returncode}; nothing written")
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError(path, exc.lineno, "$", f"invalid JSON: {exc.msg}") from None
        if not isinstance(data, dict):
            raise ValidationError(path, 1, "$", "must be a JSON object")
        return data
    finally:
        path.unlink(missing_ok=True)


def check_row(kind: str, row: dict[str, Any], where: Path, line: int = 1) -> None:
    """Schema-check a finished row and reject leftover REQUIRED markers."""
    if MARKER in json.dumps(row):
        raise ValidationError(where, line, "$", f"a required field is still {MARKER}")
    errs = schema_errors(kind, strip_nulls(row))
    if errs:
        raise ValidationError(where, line, errs[0].field, errs[0].message)


# -------------------------------------------------------------------- writing

def pick_layer(layers: list[Layer], name: str | None) -> Layer:
    """The named layer, else the highest-priority one (never silently the builtin layer)."""
    if name:
        for l in layers:
            if l.name == name:
                return l
        raise ConfigError(f"no layer named '{name}' (known: {', '.join(l.name for l in layers)})")
    return max(layers, key=lambda l: (l.priority, l.name))


def append_row(config_path: Path, layer: Layer, kind: str, row: dict[str, Any],
               filename: str = "local.jsonl") -> Path:
    """Append ``row`` to the layer's .jsonl, run full validation, and roll back on failure."""
    directory = (layer.rules_dir if kind == "rule" else layer.probes_dir) \
        or layer.root / ("rules.d" if kind == "rule" else "probes.d")
    target = directory / filename
    before = target.read_text(encoding="utf-8") if target.exists() else None
    line_no = (before.count("\n") + (0 if not before or before.endswith("\n") else 1)) + 1 if before else 1
    check_row(kind, row, target, line_no)
    directory.mkdir(parents=True, exist_ok=True)
    prefix = "" if not before or before.endswith("\n") else "\n"
    with target.open("a", encoding="utf-8") as fh:
        fh.write(prefix + json.dumps(row, separators=(",", ":")) + "\n")
    try:
        validate(config_path, use_cache=False)
    except KorbError:
        if before is None:
            target.unlink(missing_ok=True)
        else:
            target.write_text(before, encoding="utf-8")
        raise
    return target


def new_row(kind: str, edit: bool, tty: bool | None = None,
            environ: dict[str, str] | None = None) -> dict[str, Any]:
    row = placeholder(kind)
    return edit_row(row, environ) if edit else prompt_required(kind, row, tty)


def write_config(path: Path, row: dict[str, Any], force: bool = False) -> list[str]:
    """Write a pointers-only korb.json. Returns warnings about pointed-to directories that don't exist."""
    path = Path(path)
    if path.exists() and not force:
        raise ConfigError(f"{path} already exists (use --force to overwrite)")
    check_row("config", row, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    pointers = [*row.get("layers", []), *[row[k] for k in ("values", "secrets") if k in row]]
    return [f"directory does not exist yet: {p}" for p in pointers if not (path.parent / p).is_dir()]
