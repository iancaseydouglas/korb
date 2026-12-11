"""korb.json discovery, layer manifests, values and secret references."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .cache import ValidationCache, sha256_text
from .errors import ConfigError, ValidationError
from .schemas import load_schema, locate, raise_first, read_json_file

DEFAULT_CACHE_DIR = ".korb/cache"
_SECRET_RE = re.compile(r"^(env:(?P<env>[A-Za-z_][A-Za-z0-9_]*)|file:(?P<file>/.+))$")


class Secret:
    """A resolved secret. Never renders its value; call reveal() deliberately."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("Secret cannot be pickled")


@dataclass(frozen=True)
class Layer:
    name: str
    scope: str
    priority: int
    root: Path
    manifest: Path
    rules_dir: Path | None
    probes_dir: Path | None


@dataclass
class Config:
    path: Path
    layer_dirs: list[Path]
    values_dir: Path | None
    secrets_dir: Path | None
    cache_dir: Path
    text: str = ""
    layers: list[Layer] = field(default_factory=list)

    @property
    def base_dir(self) -> Path:
        return self.path.parent


def find_config(explicit: str | os.PathLike[str] | None = None,
                environ: Mapping[str, str] | None = None,
                cwd: Path | None = None) -> Path:
    """--config, then KORB_CONFIG, then ./korb.json."""
    env = os.environ if environ is None else environ
    cwd = cwd or Path.cwd()
    if explicit:
        source, candidate = "--config", Path(explicit)
    elif env.get("KORB_CONFIG"):
        source, candidate = "KORB_CONFIG", Path(env["KORB_CONFIG"])
    else:
        source, candidate = "./korb.json", Path("korb.json")
    candidate = candidate if candidate.is_absolute() else cwd / candidate
    if not candidate.is_file():
        raise ConfigError(f"korb.json not found ({source}: {candidate})")
    return candidate.resolve()


def _check(cache: ValidationCache | None, kind: str, path: Path, text: str, data: Any, line_of) -> None:
    digest = sha256_text(text)
    if cache is not None and cache.hit(kind, path, digest):
        return
    raise_first(kind, data, path, line_of)
    if cache is not None:
        cache.record(kind, path, digest)


def load_config(path: Path) -> Config:
    """Parse and schema-check korb.json, then resolve every pointer against its directory.

    korb.json is always checked in full: it names the cache directory, so it cannot be
    trusted to the cache before it has been validated.
    """
    path = Path(path).resolve()
    text, data = read_json_file(path)
    if not isinstance(data, dict):
        raise ValidationError(path, 1, "$", "korb.json must be a JSON object")
    raise_first("config", data, path, lambda e: locate(text, e.parts))
    base = path.parent

    def resolve(p: str) -> Path:
        q = Path(p)
        return (q if q.is_absolute() else base / q).resolve()

    def existing_dir(key: str, value: str, idx: int | None = None) -> Path:
        d = resolve(value)
        if not d.is_dir():
            f = key if idx is None else f"{key}[{idx}]"
            raise ValidationError(path, locate(text, [key], value), f, "directory does not exist")
        return d

    layer_dirs = [existing_dir("layers", v, i) for i, v in enumerate(data["layers"])]
    values = existing_dir("values", data["values"]) if "values" in data else None
    secrets = existing_dir("secrets", data["secrets"]) if "secrets" in data else None
    cache_dir = resolve(data.get("cache_dir", DEFAULT_CACHE_DIR))
    return Config(path, layer_dirs, values, secrets, cache_dir, text)


def load_layers(config: Config, cache: ValidationCache | None = None) -> list[Layer]:
    """Read each layer's layer.json. Precedence comes from here, not from the list order."""
    priorities = load_schema("layer")["x-scope-priorities"]
    layers: list[Layer] = []
    seen: dict[str, Path] = {}
    for root in config.layer_dirs:
        manifest = root / "layer.json"
        if not manifest.is_file():
            raise ValidationError(manifest, 1, "$", "layer manifest not found")
        text, data = read_json_file(manifest)
        if not isinstance(data, dict):
            raise ValidationError(manifest, 1, "$", "layer manifest must be a JSON object")
        _check(cache, "layer", manifest, text, data, lambda e, t=text: locate(t, e.parts))
        if data["name"] in seen:
            raise ValidationError(manifest, locate(text, ["name"]), "name",
                                  f"duplicate layer name (also in {seen[data['name']]})")
        seen[data["name"]] = manifest

        def sub(key: str, default: str) -> Path | None:
            rel = data.get(key, default)
            d = (root / rel).resolve()
            if d.is_dir():
                return d
            if key in data:
                raise ValidationError(manifest, locate(text, [key]), key, "directory does not exist")
            return None

        layers.append(Layer(
            name=data["name"], scope=data["scope"],
            priority=data.get("priority", priorities[data["scope"]]),
            root=root, manifest=manifest,
            rules_dir=sub("rules", "rules.d"), probes_dir=sub("probes", "probes.d"),
        ))
    return layers


def _cluster_file(directory: Path | None, cluster: str, what: str) -> Path:
    if directory is None:
        raise ConfigError(f"korb.json has no '{what}' directory")
    p = directory / f"{cluster}.json"
    if not p.is_file():
        raise ConfigError(f"no {what} file for cluster '{cluster}' in {directory}")
    return p


def load_values(config: Config, cluster: str, cache: ValidationCache | None = None) -> dict[str, Any]:
    p = _cluster_file(config.values_dir, cluster, "values")
    text, data = read_json_file(p)
    _check(cache, "values", p, text, data, lambda e: locate(text, e.parts))
    if "kubeconfig" in data:
        kubeconfig = Path(data["kubeconfig"]).expanduser()
        data["kubeconfig"] = str(kubeconfig if kubeconfig.is_absolute() else (config.base_dir / kubeconfig).resolve())
    return data


def resolve_secrets(config: Config, cluster: str,
                    environ: Mapping[str, str] | None = None) -> dict[str, Secret]:
    """Resolve env:/file: references in memory. Error text names the reference, never a value."""
    env = os.environ if environ is None else environ
    p = _cluster_file(config.secrets_dir, cluster, "secrets")
    text, data = read_json_file(p)
    _check(None, "secrets", p, text, data, lambda e: locate(text, e.parts))
    out: dict[str, Secret] = {}
    for key, ref in data.items():
        if key == "schema_version":
            continue
        m = _SECRET_RE.match(ref)
        assert m is not None  # guaranteed by the secrets schema
        if m.group("env"):
            if m.group("env") not in env:
                raise ConfigError(f"secret '{key}': environment variable {m.group('env')} is not set")
            out[key] = Secret(env[m.group("env")])
        else:
            try:
                out[key] = Secret(Path(m.group("file")).read_text().strip())
            except OSError as exc:
                raise ConfigError(f"secret '{key}': cannot read {m.group('file')}: {exc.strerror}") from None
    return out
