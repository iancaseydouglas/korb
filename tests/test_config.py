import json

import pytest

from korb import config as cfg
from korb.errors import ConfigError, ValidationError
from conftest import EXAMPLES


def test_find_config_precedence(tmp_path):
    for n in ("explicit", "env", "cwd"):
        (tmp_path / n).mkdir()
        (tmp_path / n / "korb.json").write_text("{}")
    env = {"KORB_CONFIG": str(tmp_path / "env/korb.json")}
    assert cfg.find_config(tmp_path / "explicit/korb.json", env, tmp_path / "cwd") == tmp_path / "explicit/korb.json"
    assert cfg.find_config(None, env, tmp_path / "cwd") == tmp_path / "env/korb.json"
    assert cfg.find_config(None, {}, tmp_path / "cwd") == tmp_path / "cwd/korb.json"


def test_find_config_missing(tmp_path):
    with pytest.raises(ConfigError, match="korb.json not found"):
        cfg.find_config(None, {}, tmp_path)


def test_relative_env_path_resolves_from_cwd(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub/korb.json").write_text("{}")
    assert cfg.find_config(None, {"KORB_CONFIG": "sub/korb.json"}, tmp_path) == tmp_path / "sub/korb.json"


def test_paths_resolve_from_korb_json_dir_not_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    c = cfg.load_config(EXAMPLES / "korb.json")
    assert c.layer_dirs == [EXAMPLES / "layers/builtin", EXAMPLES / "layers/team"]
    assert c.values_dir == EXAMPLES / "values"
    assert c.cache_dir == (EXAMPLES / "../.korb/cache").resolve()


def test_layer_precedence_comes_from_manifest_not_list_order(tmp_path):
    for name, scope, extra in (("a", "team", {}), ("b", "builtin", {}), ("c", "org", {"priority": 150})):
        d = tmp_path / name
        d.mkdir()
        (d / "layer.json").write_text(json.dumps({"schema_version": "1", "name": name, "scope": scope, **extra}))
    (tmp_path / "korb.json").write_text(json.dumps({"schema_version": "1", "layers": ["a", "b", "c"]}))
    layers = cfg.load_layers(cfg.load_config(tmp_path / "korb.json"))
    # default priority from scope; explicit priority wins
    assert {l.name: l.priority for l in layers} == {"a": 200, "b": 0, "c": 150}
    assert all(l.rules_dir is None and l.probes_dir is None for l in layers)


def test_layer_manifest_invalid_scope(tmp_path):
    d = tmp_path / "l"
    d.mkdir()
    (d / "layer.json").write_text('{\n "schema_version": "1",\n "name": "x",\n "scope": "galaxy"\n}\n')
    (tmp_path / "korb.json").write_text('{"schema_version":"1","layers":["l"]}')
    with pytest.raises(ValidationError) as ei:
        cfg.load_layers(cfg.load_config(tmp_path / "korb.json"))
    e = ei.value
    assert e.file == d / "layer.json" and (e.line, e.field) == (4, "scope")
    assert e.message == "must be one of builtin, org, team, cluster, session"


def test_layer_manifest_missing(tmp_path):
    (tmp_path / "l").mkdir()
    (tmp_path / "korb.json").write_text('{"schema_version":"1","layers":["l"]}')
    with pytest.raises(ValidationError, match="layer manifest not found"):
        cfg.load_layers(cfg.load_config(tmp_path / "korb.json"))


def test_load_values():
    c = cfg.load_config(EXAMPLES / "korb.json")
    v = cfg.load_values(c, "kind-korb-poc")
    assert v["context"] == "kind-korb-poc" and v["provider"] == "kind"


def _values_config(tmp_path, values):
    (tmp_path / "l").mkdir()
    (tmp_path / "values").mkdir()
    (tmp_path / "values" / "c.json").write_text(json.dumps(values))
    (tmp_path / "korb.json").write_text('{"schema_version":"1","layers":["l"],"values":"values"}')
    return cfg.load_config(tmp_path / "korb.json")


def test_values_kubeconfig_replaces_context_and_resolves_from_korb_json(tmp_path):
    c = _values_config(tmp_path, {"schema_version": "1", "kubeconfig": "kube/c"})
    v = cfg.load_values(c, "c")
    assert v["kubeconfig"] == str(tmp_path / "kube" / "c") and "context" not in v


def test_values_absolute_kubeconfig_is_kept(tmp_path):
    c = _values_config(tmp_path, {"schema_version": "1", "kubeconfig": "/abs/kube", "context": "x"})
    assert cfg.load_values(c, "c")["kubeconfig"] == "/abs/kube"


def test_values_need_context_or_kubeconfig(tmp_path):
    c = _values_config(tmp_path, {"schema_version": "1", "provider": "kind"})
    with pytest.raises(ValidationError) as exc:
        cfg.load_values(c, "c")
    assert exc.value.message == "must be an object that sets 'context' or 'kubeconfig'"


def test_secret_resolution_is_in_memory_and_masked(tmp_path):
    c = cfg.load_config(EXAMPLES / "korb.json")
    s = cfg.resolve_secrets(c, "kind-korb-poc", {"KORB_TOKEN": "s3cr3t-value"})
    assert s["token"].reveal() == "s3cr3t-value"
    assert "s3cr3t-value" not in repr(s) and "s3cr3t-value" not in str(s["token"])


def test_secret_file_reference(tmp_path):
    secret_file = tmp_path / "tok"
    secret_file.write_text("filevalue\n")
    sd = tmp_path / "secrets"
    sd.mkdir()
    (sd / "c.json").write_text(json.dumps({"token": f"file:{secret_file}"}))
    (tmp_path / "l").mkdir()
    (tmp_path / "korb.json").write_text('{"schema_version":"1","layers":["l"],"secrets":"secrets"}')
    c = cfg.load_config(tmp_path / "korb.json")
    assert cfg.resolve_secrets(c, "c")["token"].reveal() == "filevalue"


def test_missing_env_secret_error_names_variable_only():
    c = cfg.load_config(EXAMPLES / "korb.json")
    with pytest.raises(ConfigError, match="KORB_TOKEN is not set"):
        cfg.resolve_secrets(c, "kind-korb-poc", {})


def test_secrets_file_with_literal_value_is_rejected_without_echo(tmp_path):
    sd = tmp_path / "secrets"
    sd.mkdir()
    (sd / "c.json").write_text('{\n "token": "hunter2-literal"\n}\n')
    (tmp_path / "l").mkdir()
    (tmp_path / "korb.json").write_text('{"schema_version":"1","layers":["l"],"secrets":"secrets"}')
    c = cfg.load_config(tmp_path / "korb.json")
    with pytest.raises(ValidationError) as ei:
        cfg.resolve_secrets(c, "c")
    e = ei.value
    assert (e.line, e.field) == (2, "token")
    assert "hunter2" not in e.format()
