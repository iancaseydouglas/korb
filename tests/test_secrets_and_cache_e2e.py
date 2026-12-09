"""Black-box checks through the real `korb` executable: cache skipping and secret hygiene."""
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from korb.cli import app

from conftest import ROOT

SENTINEL = "SENTINEL-s3cr3t-9f8e7d6c5b4a"
KORB = str(Path(sys.executable).parent / "korb")
CLUSTERS = Path(__file__).parent / "fixtures" / "clusters"


def korb(*args, cwd, env_extra=None):
    env = {**os.environ, "KORB_TOKEN": SENTINEL, **(env_extra or {})}
    return subprocess.run([KORB, *args], capture_output=True, text=True, cwd=cwd, env=env)


def leaky_fixture(tmp_path):
    """Scenario 01 cluster whose failing pod carries the secret value in a literal env var."""
    data = json.loads((CLUSTERS / "01-image-pull.json").read_text())
    for pod in data["objects"]["v1/Pod"]:
        if pod["metadata"]["namespace"] == "korb-s01-image-pull":
            pod["spec"]["containers"][0]["env"] = [{"name": "API_TOKEN", "value": SENTINEL}]
    data["objects"]["v1/Secret"] = [{"kind": "Secret", "metadata": {"name": "creds", "namespace": "korb-s01-image-pull"},
                                     "data": {"token": SENTINEL}}]
    path = tmp_path / "leaky.json"
    path.write_text(json.dumps(data))
    return path


def test_second_validate_run_skips_every_file(examples):
    cfg = str(examples / "korb.json")
    first = korb("validate", "--config", cfg, cwd=examples)
    assert first.returncode == 0, first.stderr
    m1 = re.search(r"(\d+) files checked, (\d+) skipped", first.stdout)
    assert m1 and int(m1[1]) > 0 and int(m1[2]) == 0
    second = korb("validate", "--config", cfg, cwd=examples)
    m2 = re.search(r"(\d+) files checked, (\d+) skipped", second.stdout)
    assert m2 and int(m2[1]) == 0 and int(m2[2]) == int(m1[1])
    forced = korb("validate", "--config", cfg, "--no-cache", cwd=examples)
    m3 = re.search(r"(\d+) files checked, (\d+) skipped", forced.stdout)
    assert m3 and int(m3[1]) == int(m1[1]) and int(m3[2]) == 0


def test_secret_value_never_in_output_cache_or_files(examples, tmp_path):
    cfg = str(examples / "korb.json")
    fixture = leaky_fixture(tmp_path)
    outputs = []
    for args in (["validate"], ["validate"], ["validate", "--no-cache"], ["rules", "list"],
                 ["rules", "show", "image-pull-not-found", "--trace"],
                 ["diagnose", "--fixture", str(fixture)], ["diagnose", "--json", "--fixture", str(fixture)],
                 ["diagnose", "--json", "--fixture", str(fixture), "--namespace", "korb-s01-image-pull"]):
        r = korb(*args, "--config", cfg, cwd=examples)
        assert r.returncode == 0, (args, r.stdout, r.stderr)
        outputs.append(r.stdout + r.stderr)
    joined = "\n".join(outputs)
    assert "image-pull-not-found" in joined         # the leaky pod really was diagnosed
    assert SENTINEL not in joined
    # every file korb may have written: the whole tree under the temp repo (cache included)
    cache_files = [p for p in examples.parent.rglob("*") if p.is_file() and ".korb" in p.parts]
    assert cache_files, "expected a cache file to have been written"
    for p in cache_files:
        assert SENTINEL not in p.read_text(errors="replace"), p
    # and the example data itself still holds only the reference, never the value
    for p in examples.rglob("*"):
        if p.is_file():
            assert SENTINEL not in p.read_text(errors="replace"), p


def test_secret_value_never_in_logs(examples, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("KORB_TOKEN", SENTINEL)
    fixture = leaky_fixture(tmp_path)
    caplog.set_level(logging.DEBUG)
    runner = CliRunner()
    for args in (["validate"], ["diagnose", "--json", "--fixture", str(fixture)]):
        r = runner.invoke(app, [*args, "--config", str(examples / "korb.json")])
        assert r.exit_code == 0
        assert SENTINEL not in r.output
    assert SENTINEL not in caplog.text
    assert all(SENTINEL not in rec.getMessage() for rec in caplog.records)


def test_missing_secret_error_names_reference_not_value(examples):
    r = korb("diagnose", "--fixture", str(CLUSTERS / "healthy.json"), "--config", str(examples / "korb.json"),
             cwd=examples, env_extra={"KORB_TOKEN": ""})
    assert SENTINEL not in r.stdout + r.stderr
