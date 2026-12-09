"""Schema loading, field-level error extraction and source-line lookup."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .errors import ValidationError

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schemas"
KINDS = ("config", "layer", "rule", "probe", "values", "secrets")


@lru_cache(maxsize=None)
def load_schema(kind: str) -> dict[str, Any]:
    schema = json.loads((SCHEMA_DIR / f"{kind}.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return schema


@lru_cache(maxsize=None)
def _validator(kind: str) -> Draft202012Validator:
    return Draft202012Validator(load_schema(kind))


@dataclass(frozen=True)
class FieldError:
    field: str
    message: str
    parts: tuple[str | int, ...]


def field_name(parts: tuple[str | int, ...] | list[str | int]) -> str:
    out = ""
    for p in parts:
        out += f"[{p}]" if isinstance(p, int) else (f".{p}" if out else p)
    return out or "$"


def strip_nulls(value: Any) -> Any:
    """Remove null-valued keys: in a partial row, null means 'delete this field'."""
    if isinstance(value, dict):
        return {k: strip_nulls(v) for k, v in value.items() if v is not None}
    return value


def _describe(err: Any) -> str:
    """Human message that never echoes the offending instance (it may be a secret)."""
    schema = err.schema if isinstance(err.schema, dict) else {}
    if "x-message" in schema:
        return schema["x-message"]
    v, val = err.validator, err.validator_value
    if v == "enum":
        return "must be one of " + ", ".join(str(x) for x in val)
    if v == "const":
        return f"must be {json.dumps(val)}"
    if v == "type":
        return "must be of type " + (" or ".join(val) if isinstance(val, list) else val)
    if v == "pattern":
        return "does not match the required pattern"
    if v == "minLength":
        return "must not be empty" if val == 1 else f"must have at least {val} characters"
    if v == "minItems":
        return f"must have at least {val} item(s)"
    if v == "minimum":
        return f"must be >= {val}"
    if v == "uniqueItems":
        return "items must be unique"
    if v in ("anyOf", "oneOf"):
        return "does not match any allowed form"
    return f"violates the '{v}' constraint"


def schema_errors(kind: str, instance: Any) -> list[FieldError]:
    """All schema violations of ``instance``, sorted by field name."""
    out: list[FieldError] = []
    for err in _validator(kind).iter_errors(instance):
        base = tuple(err.absolute_path)
        if err.validator == "required":
            for name in err.validator_value:
                if isinstance(err.instance, dict) and name not in err.instance:
                    out.append(FieldError(field_name(base + (name,)), "is required", base + (name,)))
        elif err.validator == "additionalProperties":
            declared = set(err.schema.get("properties", {}))
            for name in err.instance:
                if name not in declared:
                    out.append(FieldError(field_name(base + (name,)), "unexpected property", base + (name,)))
        else:
            out.append(FieldError(field_name(base), _describe(err), base))
    return sorted(out, key=lambda e: (e.field, e.message))


def locate(text: str, parts: tuple[str | int, ...] | list[str | int], value: str | None = None) -> int:
    """Best-effort 1-based line of a field inside pretty-printed JSON text."""
    lines = text.splitlines()
    start = 0
    found = 0
    for part in parts:
        if isinstance(part, int):
            continue
        needle = f'"{part}"'
        for i in range(start, len(lines)):
            if needle in lines[i]:
                start = i
                found = i
                break
    if value is not None:
        needle = json.dumps(value)
        for i in range(found, len(lines)):
            if needle in lines[i]:
                return i + 1
    return found + 1 if lines else 1


def read_json_file(path: Path) -> tuple[str, Any]:
    """Read and parse a JSON file; malformed JSON raises ValidationError at its line."""
    text = Path(path).read_text(encoding="utf-8")
    try:
        return text, json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(path, exc.lineno, "$", f"invalid JSON: {exc.msg}") from None


def raise_first(kind: str, instance: Any, file: Path, line_of) -> None:
    errors = schema_errors(kind, instance)
    if errors:
        e = errors[0]
        raise ValidationError(file, line_of(e), e.field, e.message)
