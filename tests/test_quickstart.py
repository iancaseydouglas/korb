"""Offline checks of the Makefile and poc/quickstart.sh (no docker needed)."""
import os
import re
import shutil
import subprocess

import pytest

from conftest import ROOT

QS = ROOT / "poc" / "quickstart.sh"
BOOT = ROOT / "poc" / "kind-bootstrap.sh"
MAKEFILE = (ROOT / "Makefile").read_text()


def run(script, *args, env=None, path=None):
    e = {**os.environ, **(env or {})}
    if path is not None:
        e["PATH"] = path
    return subprocess.run([str(script), *args], capture_output=True, text=True, env=e)


@pytest.mark.parametrize("script", [QS, BOOT])
def test_scripts_syntax_and_strict_mode(script):
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    assert "set -Eeuo pipefail" in script.read_text() or "set -euo pipefail" in script.read_text()
    assert script.stat().st_mode & 0o111


@pytest.mark.parametrize("target", ["quickstart", "prereqs", "venv", "up", "validate", "test",
                                    "scenario", "down", "clean"])
def test_makefile_declares_target(target):
    assert re.search(rf"^{target}:", MAKEFILE, re.M)
    assert re.search(rf"^\.PHONY:.*\b{target}\b", MAKEFILE, re.M)


def test_clean_only_removes_venv_and_cache():
    assert re.search(r"^\trm -rf \.venv \.korb examples/\.korb$", MAKEFILE, re.M)


def test_missing_docker_reports_clearly_with_no_install(tmp_path):
    # PATH holds only the tools bash needs (via symlinks), never docker.
    for tool in ("bash", "dirname", "grep", "printf", "id", "env", "curl", "sudo", "python3"):
        found = shutil.which(tool)
        if found:
            (tmp_path / tool).symlink_to(found)
    r = run(QS, "prereqs", env={"KORB_NO_INSTALL": "1"}, path=str(tmp_path))
    assert r.returncode == 1
    assert "docker is not installed" in r.stderr and "KORB_NO_INSTALL=1" in r.stderr
    assert "FAILED at step: prerequisites" in r.stderr


def test_docker_group_hint_when_permission_denied(tmp_path):
    for t in ("kind", "kubectl"):
        (tmp_path / t).write_text("#!/bin/sh\nexit 0\n")
    (tmp_path / "docker").write_text(
        "#!/bin/sh\necho 'permission denied while trying to connect to the Docker daemon' >&2\nexit 1\n")
    for f in tmp_path.iterdir():
        f.chmod(0o755)
    r = run(QS, "prereqs", path=f"{tmp_path}:{os.environ['PATH']}")
    assert r.returncode == 1
    assert "newgrp docker" in r.stderr and "usermod -aG docker" in r.stderr


def test_scenario_requires_number():
    r = run(QS, "scenario", "x")
    assert r.returncode == 2 and "scenario number required" in r.stderr


def test_unknown_subcommand_usage():
    assert run(QS, "bogus").returncode == 64


def _bare_path(tmp_path, tools):
    for tool in tools:
        found = shutil.which(tool)
        if found:
            (tmp_path / tool).symlink_to(found)
    return str(tmp_path)


def test_missing_curl_and_sudo_print_install_hints(tmp_path):
    path = _bare_path(tmp_path, ("bash", "dirname", "grep", "printf", "id", "env", "python3"))
    r = run(QS, "prereqs", env={"KORB_NO_INSTALL": "1"}, path=path)
    if os.geteuid() == 0:
        assert "sudo is missing" not in r.stderr
    else:
        assert "sudo is missing" in r.stderr
    assert r.returncode == 1
    assert "curl is missing" in r.stderr
    assert "apt-get install -y curl" in r.stderr or "dnf install -y curl" in r.stderr \
        or "package manager" in r.stderr
    assert "FAILED at step: prerequisites" in r.stderr


def test_old_python_is_rejected_with_hint(tmp_path):
    path = _bare_path(tmp_path, ("bash", "dirname", "grep", "printf", "id", "env", "curl", "sudo"))
    fake = tmp_path / "python3"
    fake.write_text("#!/bin/sh\n[ \"$1\" = -c ] && case \"$2\" in *'print('*) echo 3.9; exit 0;; *) exit 1;; esac\nexit 1\n")
    fake.chmod(0o755)
    r = run(QS, "prereqs", env={"KORB_NO_INSTALL": "1"}, path=path)
    assert r.returncode == 1
    assert "Python 3.11+ is required but python3 is 3.9" in r.stderr
    assert "PYTHON=" in r.stderr


def test_missing_venv_module_prints_hint(tmp_path):
    path = _bare_path(tmp_path, ("bash", "dirname", "grep", "printf", "id", "env", "curl", "sudo"))
    fake = tmp_path / "python3"
    fake.write_text("#!/bin/sh\ncase \"$2\" in *'import venv'*) exit 1;; *) exit 0;; esac\n")
    fake.chmod(0o755)
    r = run(QS, "prereqs", env={"KORB_NO_INSTALL": "1"}, path=path)
    assert r.returncode == 1
    assert "python3-venv is not available" in r.stderr


def test_down_is_idempotent_without_kind(tmp_path):
    path = _bare_path(tmp_path, ("bash", "dirname", "grep", "printf", "id", "env"))
    r = run(BOOT, "down", path=path)
    assert r.returncode == 0
    assert "nothing to do" in r.stderr and "no cluster korb-poc to delete" in r.stderr


SCENARIOS = sorted(p.name for p in (ROOT / "poc" / "scenarios").iterdir())


@pytest.mark.parametrize("name", SCENARIOS)
def test_verify_and_scenario_flow_against_real_korb_output(name, tmp_path):
    """break/verify/reset with a no-op kubectl and korb run on the matching offline fixture."""
    n = int(name[:2])
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("#!/bin/sh\nexit 0\n")
    korb = tmp_path / "korb-fixture"
    korb.write_text(
        "#!/bin/sh\nexec %s diagnose --json --config %s --fixture %s\n"
        % (ROOT / ".venv/bin/korb", ROOT / "examples/korb.json", ROOT / "tests/fixtures/clusters" / f"{name}.json"))
    for f in (kubectl, korb):
        f.chmod(0o755)
    env = {"KORB_BIN": str(korb), "VERIFY_TIMEOUT": "5"}
    path = f"{tmp_path}:{os.environ['PATH']}"
    for sub in ("break", "verify", "reset"):
        r = run(BOOT, sub, str(n), env=env, path=path)
        assert r.returncode == 0, (sub, r.stderr)
