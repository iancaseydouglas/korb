"""CEL evaluation of probe expressions and {{target.x}} substitution in fetch params."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Mapping

import celpy
from celpy import CELEvalError as _CELEvalError, CELParseError
from celpy.adapter import json_to_cel

from .errors import KorbError


class CelError(KorbError):
    """A probe expression could not be compiled or evaluated to a bool."""


class TemplateError(KorbError):
    """A {{...}} reference in a fetch parameter could not be resolved."""


_ENV = celpy.Environment()
_TEMPLATE_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
# `target.name` / `target.namespace` are shorthands for the object's metadata.
_ALIASES = {"name": ("metadata", "name"), "namespace": ("metadata", "namespace"),
            "uid": ("metadata", "uid")}


@lru_cache(maxsize=512)
def compile_expr(expr: str):
    """Compile a CEL expression into a reusable program."""
    try:
        return _ENV.program(_ENV.compile(expr))
    except CELParseError as exc:
        raise CelError(f"CEL syntax error: {exc}") from None


def to_cel(value: Any) -> Any:
    """Convert plain JSON-style Python data to CEL types."""
    return json_to_cel(value)


def evaluate(expr: str, target: Mapping[str, Any], fetched: Mapping[str, Any] | None = None) -> bool:
    """Evaluate ``expr`` with ``target`` and each fetch result under its ``as`` name.

    Returns a bool. Evaluation problems (missing field, wrong type, non-bool result)
    raise CelError; callers decide whether that means "not matched".
    """
    fetched = fetched or {}
    if "target" in fetched:
        raise CelError("a fetch result may not use the reserved name 'target'")
    activation = {"target": to_cel(target)}
    activation.update({name: to_cel(val) for name, val in fetched.items()})
    try:
        result = compile_expr(expr).evaluate(activation)
    except _CELEvalError as exc:
        raise CelError(f"CEL evaluation error: {exc.args[0] if exc.args else exc}") from None
    except (TypeError, ValueError, KeyError) as exc:
        raise CelError(f"CEL evaluation error: {exc}") from None
    if isinstance(result, _CELEvalError):
        raise CelError(f"CEL evaluation error: {result.args[0] if result.args else result}")
    if not isinstance(result, celpy.celtypes.BoolType):
        raise CelError(f"expression must return a bool, got {type(result).__name__}")
    return bool(result)


def _lookup(target: Mapping[str, Any], path: str) -> Any:
    parts = path.split(".")
    if parts[0] != "target" or len(parts) < 2:
        raise TemplateError(f"unsupported template reference '{{{{{path}}}}}': must start with 'target.'")
    rest = parts[1:]
    if rest[0] in _ALIASES and rest[0] not in target:
        rest = list(_ALIASES[rest[0]]) + rest[1:]
    node: Any = target
    for p in rest:
        if isinstance(node, Mapping) and p in node:
            node = node[p]
        elif rest[0] == "metadata" and rest[-1] == "namespace" and p == "namespace":
            return ""           # cluster-scoped objects have no namespace
        else:
            raise TemplateError(f"template reference '{{{{{path}}}}}' not found in target")
    if isinstance(node, (Mapping, list)):
        raise TemplateError(f"template reference '{{{{{path}}}}}' is not a scalar")
    return "" if node is None else node


def render(template: str, target: Mapping[str, Any]) -> str:
    """Replace each {{target.path}} with the value found in ``target``."""
    return _TEMPLATE_RE.sub(lambda m: str(_lookup(target, m.group(1))), template)


def render_params(params: Mapping[str, Any], target: Mapping[str, Any]) -> dict[str, Any]:
    """Substitute templates in every string value of a fetch spec."""
    return {k: render(v, target) if isinstance(v, str) else v for k, v in params.items()}
