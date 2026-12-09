"""Load JSON Lines partials, remembering the file and line of every row."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ValidationError


@dataclass(frozen=True)
class Row:
    data: Any
    file: Path
    line: int


def jsonl_files(directory: Path) -> list[Path]:
    """All *.jsonl files in a directory. Order carries no meaning; sorted for stable errors."""
    return sorted(p for p in Path(directory).glob("*.jsonl") if p.is_file())


def load_jsonl(path: Path) -> tuple[list[Row], str]:
    """Parse one .jsonl file. Returns (rows, raw text). Blank lines are skipped."""
    text = Path(path).read_text(encoding="utf-8")
    rows: list[Row] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError(path, lineno, "$", f"invalid JSON: {exc.msg} (column {exc.colno})") from None
        rows.append(Row(data, Path(path), lineno))
    return rows, text


def load_dir(directory: Path) -> list[tuple[Path, list[Row], str]]:
    return [(p, *load_jsonl(p)) for p in jsonl_files(directory)]
