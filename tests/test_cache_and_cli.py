import json

from typer.testing import CliRunner

from korb.cli import app
from korb.validate import validate

runner = CliRunner()


def test_second_run_skips_every_file(examples):
    first = validate(examples / "korb.json")
    assert first.checked and not first.skipped
    second = validate(examples / "korb.json")
    assert not second.checked
    assert set(second.skipped) == set(first.checked)


def test_no_cache_forces_full_check(examples):
    first = validate(examples / "korb.json")
    forced = validate(examples / "korb.json", use_cache=False)
    assert set(forced.checked) == set(first.checked) and not forced.skipped


def test_changed_file_is_rechecked_others_skipped(examples):
    validate(examples / "korb.json")
    f = examples / "layers/team/probes.d/overrides.jsonl"
    f.write_text(f.read_text().replace("annotated", "documented"))
    r = validate(examples / "korb.json")
    assert r.checked == [f]
    assert len(r.skipped) == 9


def test_cache_does_not_hide_a_new_error(examples):
    validate(examples / "korb.json")
    f = examples / "layers/team/rules.d/overrides.jsonl"
    f.write_text(f.read_text().replace('"critical"', '"urgent"'))
    from korb.errors import ValidationError
    import pytest
    with pytest.raises(ValidationError) as ei:
        validate(examples / "korb.json")
    assert (ei.value.file, ei.value.line, ei.value.field) == (f, 1, "severity")


def test_cache_holds_only_paths_and_digests_never_secrets(examples, monkeypatch):
    monkeypatch.setenv("KORB_TOKEN", "super-secret-token-value")
    validate(examples / "korb.json")
    cache = (examples.parent / ".korb/cache/validate.json").read_text()
    assert "super-secret-token-value" not in cache
    data = json.loads(cache)
    assert set(data) == {"fingerprint", "files"}
    assert all(len(v) == 64 for v in data["files"].values())


def test_cli_validate_ok_and_cached(examples):
    cfg = str(examples / "korb.json")
    r1 = runner.invoke(app, ["validate", "--config", cfg])
    assert r1.exit_code == 0 and "0 skipped" in r1.output
    r2 = runner.invoke(app, ["validate", "--config", cfg])
    assert r2.exit_code == 0 and "0 files checked, 10 skipped" in r2.output
    r3 = runner.invoke(app, ["validate", "--config", cfg, "--no-cache"])
    assert "10 files checked, 0 skipped" in r3.output


def test_cli_validate_failure_exit_2_with_exact_message(broken):
    root = broken("bad_severity")
    r = runner.invoke(app, ["validate", "--config", str(root / "korb.json")])
    assert r.exit_code == 2
    assert r.output.strip().endswith("layer/rules.d/net.jsonl:3: severity: must be one of low, medium, high, critical")


def test_cli_uses_korb_config_env(broken):
    root = broken("unknown_probe")
    r = runner.invoke(app, ["validate"], env={"KORB_CONFIG": str(root / "korb.json")})
    assert r.exit_code == 2 and "a.jsonl:2: match.probe: unknown probe 'ghost'" in r.output


def test_cli_missing_config_exit_2(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KORB_CONFIG", raising=False)
    r = runner.invoke(app, ["validate"])
    assert r.exit_code == 2 and "korb.json not found" in r.output


def test_cli_cwd_korb_json_is_found(examples, monkeypatch):
    monkeypatch.chdir(examples)
    monkeypatch.delenv("KORB_CONFIG", raising=False)
    assert runner.invoke(app, ["validate"]).exit_code == 0
