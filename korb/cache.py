"""sha256-keyed validation cache. Stores only paths and digests, never file content."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

CACHE_FILE = "validate.json"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def schemas_fingerprint(schema_dir: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(schema_dir.glob("*.schema.json")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


class ValidationCache:
    """Remembers which (kind, file, digest) triples already passed schema validation."""

    def __init__(self, cache_dir: Path, fingerprint: str, enabled: bool = True) -> None:
        self.path = Path(cache_dir) / CACHE_FILE
        self.fingerprint = fingerprint
        self.enabled = enabled
        self._entries: dict[str, str] = {}
        self.checked: list[Path] = []
        self.skipped: list[Path] = []
        if enabled and self.path.is_file():
            try:
                data = json.loads(self.path.read_text())
                if data.get("fingerprint") == fingerprint and isinstance(data.get("files"), dict):
                    self._entries = {str(k): str(v) for k, v in data["files"].items()}
            except (OSError, ValueError):
                self._entries = {}

    @staticmethod
    def _key(kind: str, file: Path) -> str:
        return f"{kind}:{Path(file).resolve()}"

    def hit(self, kind: str, file: Path, digest: str) -> bool:
        ok = self.enabled and self._entries.get(self._key(kind, file)) == digest
        (self.skipped if ok else self.checked).append(Path(file))
        return ok

    def record(self, kind: str, file: Path, digest: str) -> None:
        self._entries[self._key(kind, file)] = digest

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"fingerprint": self.fingerprint, "files": self._entries}
        self.path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
