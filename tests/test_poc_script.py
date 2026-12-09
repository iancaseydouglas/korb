"""Static and offline checks of poc/kind-bootstrap.sh and kind-config.yaml (no docker needed)."""
import json
import shutil
import subprocess

import pytest
import yaml

from conftest import ROOT

SCRIPT = ROOT / "poc" / "kind-bootstrap.sh"


def run(*args):
    return subprocess.run([str(SCRIPT), *args], capture_output=True, text=True)


def test_bash_syntax_is_valid():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_shellcheck_clean():
    exe = shutil.which("shellcheck") or (str(ROOT / ".venv/bin/shellcheck")
                                        if (ROOT / ".venv/bin/shellcheck").exists() else None)
    if exe is None:
        pytest.skip("shellcheck is not installed; bash -n covers syntax in test_bash_syntax_is_valid")
    assert subprocess.run([exe, str(SCRIPT)], capture_output=True, text=True).returncode == 0


def test_script_is_strict_executable_and_pins_kind():
    text = SCRIPT.read_text()
    assert text.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in text
    assert 'KIND_VERSION="${KIND_VERSION:-v' in text
    assert SCRIPT.stat().st_mode & 0o111


def test_unknown_subcommand_prints_usage():
    r = run("bogus")
    assert r.returncode == 64 and "up | down | break <n> | reset <n> | verify <n>" in r.stderr


@pytest.mark.parametrize("sub", ["break", "reset", "verify"])
def test_scenario_subcommands_reject_bad_number(sub):
    assert run(sub, "9").returncode == 1
    assert run(sub, "abc").returncode == 1
    assert "no scenario 09" in run(sub, "9").stderr


def test_kind_config_shape():
    cfg = yaml.safe_load((ROOT / "poc" / "kind-config.yaml").read_text())
    roles = [n["role"] for n in cfg["nodes"]]
    assert roles == ["control-plane", "worker", "worker"]
    ports = {(m["hostPort"], m["containerPort"]) for m in cfg["nodes"][0]["extraPortMappings"]}
    assert ports == {(80, 80), (443, 443)}


def test_expected_json_shape():
    for d in sorted((ROOT / "poc" / "scenarios").iterdir()):
        exp = json.loads((d / "expected.json").read_text())
        assert {"scenario", "namespace", "rule_id", "target"} <= set(exp)
        assert (d / "break.yaml").is_file()
