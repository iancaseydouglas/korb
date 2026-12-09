"""Error types shared by every korb module."""
from __future__ import annotations

import os
from pathlib import Path


class KorbError(Exception):
    """Base class for errors that the CLI reports with exit code 2."""


class ConfigError(KorbError):
    """The meta-config could not be located or used (no file/line applies)."""


def display_path(path: Path) -> str:
    """Path relative to the working directory when inside it, else absolute."""
    path = Path(path)
    try:
        return os.path.relpath(path) if Path.cwd() in (path, *path.parents) else str(path)
    except (OSError, ValueError):
        return str(path)


class ValidationError(KorbError):
    """A single validation failure, rendered as ``file:line: field: message``."""

    def __init__(self, file: Path, line: int, field: str, message: str) -> None:
        self.file = Path(file)
        self.line = line
        self.field = field
        self.message = message
        super().__init__(self.format())

    def format(self) -> str:
        return f"{display_path(self.file)}:{self.line}: {self.field}: {self.message}"
