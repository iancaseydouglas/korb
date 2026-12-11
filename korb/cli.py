"""korb command line. Validation runs before every command except `config new`."""
from __future__ import annotations

import json
import sys
from typing import Any, Optional

import typer

from .config import find_config, load_values, resolve_secrets
from .errors import ConfigError, KorbError
from .fetch import BackendError, make_backend
from .scaffold import append_row, new_row, pick_layer, write_config
from .validate import ValidationResult, validate as run_validate

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="Diagnose why a Kubernetes cluster is unhealthy.")
rules_app = typer.Typer(no_args_is_help=True, help="Inspect and create rules.")
probes_app = typer.Typer(no_args_is_help=True, help="Create probes.")
config_app = typer.Typer(no_args_is_help=True, help="Create korb.json.")
app.add_typer(rules_app, name="rules")
app.add_typer(probes_app, name="probes")
app.add_typer(config_app, name="config")

ConfigOpt = typer.Option(None, "--config", help="Path to korb.json (else $KORB_CONFIG, else ./korb.json).")
NoCacheOpt = typer.Option(False, "--no-cache", help="Ignore the validation cache and check every file.")


def _fail(exc: KorbError) -> typer.Exit:
    typer.echo(str(exc), err=True)
    return typer.Exit(3 if isinstance(exc, BackendError) else 2)


def _validated(config: Optional[str], no_cache: bool) -> tuple[Any, ValidationResult]:
    path = find_config(config)
    return path, run_validate(path, use_cache=not no_cache)


@app.callback()
def main() -> None:
    """korb: data-driven Kubernetes diagnosis."""


@app.command()
def validate(config: Optional[str] = ConfigOpt, no_cache: bool = NoCacheOpt) -> None:
    """Validate korb.json, layers, rules, probes, values and secret references."""
    try:
        _, result = _validated(config, no_cache)
    except KorbError as exc:
        raise _fail(exc)
    typer.echo(f"OK: {len(result.rules)} rules, {len(result.probes)} probes, "
               f"{len(result.checked)} files checked, {len(result.skipped)} skipped (cached)")


@rules_app.command("list")
def rules_list(config: Optional[str] = ConfigOpt, no_cache: bool = NoCacheOpt) -> None:
    """List the merged rules."""
    try:
        _, result = _validated(config, no_cache)
    except KorbError as exc:
        raise _fail(exc)
    for rid in sorted(result.rules):
        d = result.rules[rid].data
        state = "on " if d.get("enabled", True) else "off"
        typer.echo(f"{rid:40} {state} {d.get('severity', ''):8} {d.get('match', {}).get('kind', ''):12} "
                   f"{d.get('title', '')}")


def _dig(data: dict[str, Any], dotted: str) -> Any:
    for p in dotted.split("."):
        data = data[p]
    return data


@rules_app.command("show")
def rules_show(rule_id: str = typer.Argument(..., metavar="ID"),
               trace: bool = typer.Option(False, "--trace", help="Show which layer and file set each field."),
               config: Optional[str] = ConfigOpt, no_cache: bool = NoCacheOpt) -> None:
    """Show one merged rule."""
    try:
        _, result = _validated(config, no_cache)
    except KorbError as exc:
        raise _fail(exc)
    merged = result.rules.get(rule_id)
    if merged is None:
        typer.echo(f"no rule with id '{rule_id}'", err=True)
        raise typer.Exit(2)
    if not trace:
        typer.echo(json.dumps(merged.data, indent=2))
        return
    typer.echo(f"{rule_id}")
    for path in sorted(merged.trace):
        try:
            value = json.dumps(_dig(merged.data, path))
        except (KeyError, TypeError):
            continue
        sources = merged.trace[path]
        origin = " + ".join(f"{s.layer} ({_rel(s.file)}:{s.line})" for s in sources)
        typer.echo(f"  {path}: {value}\n      <- {origin}")


def _rel(path: Any) -> str:
    from .errors import display_path
    return display_path(path)


def _scaffold(kind: str, config: Optional[str], layer: Optional[str], edit: bool, filename: str,
              no_cache: bool) -> None:
    try:
        path, result = _validated(config, no_cache)
        target_layer = pick_layer(result.layers, layer)
        row = new_row(kind, edit)
        written = append_row(path, target_layer, kind, row, filename)
    except KorbError as exc:
        raise _fail(exc)
    typer.echo(f"added {kind} '{row['id']}' to {_rel(written)}")


@rules_app.command("new")
def rules_new(layer: Optional[str] = typer.Option(None, "--layer", help="Layer name (default: highest priority)."),
              edit: bool = typer.Option(False, "--edit", help="Open $EDITOR on a full placeholder."),
              file: str = typer.Option("local.jsonl", "--file", help="File in rules.d to append to."),
              config: Optional[str] = ConfigOpt, no_cache: bool = NoCacheOpt) -> None:
    """Create a rule and append it to a layer."""
    _scaffold("rule", config, layer, edit, file, no_cache)


@probes_app.command("new")
def probes_new(layer: Optional[str] = typer.Option(None, "--layer", help="Layer name (default: highest priority)."),
               edit: bool = typer.Option(False, "--edit", help="Open $EDITOR on a full placeholder."),
               file: str = typer.Option("local.jsonl", "--file", help="File in probes.d to append to."),
               config: Optional[str] = ConfigOpt, no_cache: bool = NoCacheOpt) -> None:
    """Create a probe and append it to a layer."""
    _scaffold("probe", config, layer, edit, file, no_cache)


@config_app.command("new")
def config_new(edit: bool = typer.Option(False, "--edit", help="Open $EDITOR on a full placeholder."),
               force: bool = typer.Option(False, "--force", help="Overwrite an existing file."),
               config: Optional[str] = typer.Option(None, "--config", help="Where to write korb.json (default ./korb.json).")) -> None:
    """Create korb.json (pointers only)."""
    from pathlib import Path
    try:
        row = new_row("config", edit)
        dest = Path(config) if config else Path("korb.json")
        warnings = write_config(dest, row, force)
    except KorbError as exc:
        raise _fail(exc)
    for w in warnings:
        typer.echo(f"warning: {w}", err=True)
    typer.echo(f"wrote {dest}")


def _pick_values(result: ValidationResult, cluster: Optional[str]) -> tuple[dict[str, Any], str] | None:
    """Values for --cluster, or the only values file if there is exactly one."""
    vdir = result.config.values_dir
    if vdir is None:
        return None
    names = sorted(p.stem for p in vdir.glob("*.json"))
    if cluster is None:
        if len(names) != 1:
            return None
        cluster = names[0]
    return load_values(result.config, cluster), cluster


@app.command()
def diagnose(namespace: Optional[str] = typer.Option(None, "--namespace", "-n", help="Only check this namespace."),
             as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
             cluster: Optional[str] = typer.Option(None, "--cluster", help="Values/secrets file name (without .json)."),
             fixture: Optional[str] = typer.Option(None, "--fixture", help="Serve objects from a JSON fixture instead of a cluster."),
             config: Optional[str] = ConfigOpt, no_cache: bool = NoCacheOpt) -> None:
    """Find out why the cluster is unhealthy."""
    from .diagnose import diagnose as run, format_findings, scrub
    try:
        _, result = _validated(config, no_cache)
        values: dict[str, Any] = {}
        secret_values: list[str] = []
        token = None
        picked = _pick_values(result, cluster)
        if picked:
            values, cluster = picked
        if not fixture and cluster and result.config.secrets_dir and (result.config.secrets_dir / f"{cluster}.json").is_file():
            try:
                secrets = resolve_secrets(result.config, cluster)
                secret_values = [s.reveal() for s in secrets.values()]
                token = secrets["token"].reveal() if "token" in secrets else None
            except ConfigError as exc:
                typer.echo(f"warning: {exc}; continuing without secrets", err=True)
        if fixture:
            backend = make_backend("fake", fixture=fixture)
        else:
            backend = make_backend("kubernetes", context=values.get("context"), token=token,
                                   kubeconfig=values.get("kubeconfig"))
        outcome = run(backend, result.rules, result.probes, values, namespace)
    except KorbError as exc:
        raise _fail(exc)
    text = json.dumps(outcome.to_dict(), indent=2) if as_json else format_findings(outcome)
    typer.echo(scrub(text, secret_values))
