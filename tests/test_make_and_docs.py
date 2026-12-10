"""Makefile dry-runs and README/Makefile/script consistency; shell script quality."""
import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import ROOT

MAKEFILE = (ROOT / "Makefile").read_text()
README = (ROOT / "README.md").read_text()  # keep the exact text; tests strip as needed
QS = (ROOT / "poc" / "quickstart.sh").read_text()
BOOT = (ROOT / "poc" / "kind-bootstrap.sh").read_text()
SCRIPTS = sorted((ROOT / "poc").glob("*.sh"))


def dry(*args):
    """`make -n` prints the recipes without running any of them."""
    env = {**os.environ, "KORB_NO_INSTALL": "1"}
    for k in ("CNI", "SCENARIOS", "KORB_SCENARIOS"):
        env.pop(k, None)
    r = subprocess.run(["make", "-n", *args], capture_output=True, text=True, cwd=ROOT, env=env)
    assert r.returncode == 0, r.stderr
    return [l.strip() for l in r.stdout.splitlines() if l.strip()]


def steps(lines):
    """['poc/quickstart.sh up --cni kindnet', ...] -> ['up', ...]"""
    return [l.split()[1] for l in lines if l.startswith("poc/quickstart.sh ")]


# ------------------------------------------------------------------------------ dry runs

def test_quickstart_dry_run_has_no_scenario_step():
    lines = dry("quickstart")
    assert steps(lines) == ["prereqs", "venv", "validate", "up", "health", "summary"]
    assert not any("scenario" in l or "break" in l for l in lines)
    assert all("--cni kindnet" in l for l in lines if l.split()[1] in ("prereqs", "up", "health", "summary"))


@pytest.mark.parametrize("value", ["", "0"])
def test_quickstart_with_empty_or_zero_scenarios_has_no_scenario_step(value):
    assert "run-scenarios" not in steps(dry("quickstart", f"SCENARIOS={value}"))


@pytest.mark.parametrize("value", ["all", "1", "1,3,5"])
def test_quickstart_with_scenarios_adds_the_scenario_step_after_the_gate(value):
    lines = dry("quickstart", f"SCENARIOS={value}")
    assert steps(lines) == ["prereqs", "venv", "validate", "up", "health", "run-scenarios", "summary"]
    assert f"poc/quickstart.sh run-scenarios --cni kindnet --scenarios {value}" in lines


def test_healthy_dry_run_never_includes_scenarios():
    assert steps(dry("healthy")) == ["prereqs", "venv", "validate", "up", "health", "summary"]
    assert "run-scenarios" not in steps(dry("healthy", "SCENARIOS=all"))


def test_up_is_cluster_only():
    assert steps(dry("up")) == ["up"]


def test_cilium_dry_run_uses_cilium_everywhere_and_cannot_be_overridden():
    for args in (["cilium"], ["cilium", "CNI=kindnet"], ["healthy", "CNI=cilium"], ["quickstart", "CNI=cilium"]):
        lines = dry(*args)
        assert steps(lines)[:5] == ["prereqs", "venv", "validate", "up", "health"]
        assert all("--cni cilium" in l for l in lines if l.split()[1] in ("prereqs", "up", "health", "summary"))
    assert "run-scenarios" not in steps(dry("cilium", "SCENARIOS=all"))


def test_scenarios_target_is_an_opt_in_that_gates_first():
    lines = dry("scenarios")
    assert steps(lines) == ["health", "run-scenarios", "summary"]
    assert "poc/quickstart.sh run-scenarios --cni kindnet --scenarios all" in lines
    assert "poc/quickstart.sh run-scenarios --cni kindnet --scenarios 2,4" in dry("scenarios", "SCENARIOS=2,4")
    assert "--scenarios all" in " ".join(dry("scenarios", "SCENARIOS=0"))


def test_break_revert_scenario_pass_the_number():
    assert dry("break", "N=3") == ['poc/quickstart.sh break "3" --cni kindnet']
    assert dry("revert", "N=3") == ['poc/quickstart.sh revert "3" --cni kindnet']
    assert dry("scenario", "N=4") == ['poc/quickstart.sh scenario "4" --cni kindnet']


def test_health_target_reruns_only_the_gate():
    assert steps(dry("health")) == ["health"]


def test_make_help_lists_every_target():
    out = subprocess.run(["make", "help"], capture_output=True, text=True, cwd=ROOT).stdout
    for t in phony_targets() - {"help"}:
        assert re.search(rf"^\s+{t}\b", out, re.M), t


# ------------------------------------------------------------------------------ README <-> Makefile

def phony_targets():
    return {t for line in re.findall(r"^\.PHONY:(.*)$", MAKEFILE, re.M) for t in line.split()}


def readme_section(title):
    m = re.search(rf"^#+ {re.escape(title)}\n(.*?)(?=^#{{2,3}} |\Z)", README, re.M | re.S)
    assert m, title
    return m.group(1)


def test_every_make_target_is_declared_phony_and_has_a_rule():
    for t in phony_targets():
        assert re.search(rf"^{t}:", MAKEFILE, re.M), t


def test_readme_make_targets_match_the_makefile_exactly():
    documented = set(re.findall(r"^\| `make (\w[\w-]*)[^`]*` \|", readme_section("Make targets"), re.M))
    assert documented == phony_targets()


def test_readme_quick_start_commands_use_real_targets():
    block = readme_section("Quick start")
    used = set(re.findall(r"\bmake (\w[\w-]*)", block))
    assert used and used <= phony_targets()
    assert "make quickstart" in block and "make break N=4" in block and "make revert N=4" in block


def test_every_make_variable_in_the_makefile_is_documented():
    docs = readme_section("Quick start options")
    for var in ("CNI", "SCENARIOS", "KORB_SCENARIOS"):
        assert f"$({var})" in MAKEFILE or re.search(rf"^(export )?{var}\s*(\?=|:=|=)", MAKEFILE, re.M), var
        assert f"| `{var}` |" in docs, var


def test_readme_env_variables_exist_in_the_scripts():
    docs = readme_section("Quick start options")
    names = re.findall(r"^\| `([A-Z][A-Z0-9_]+)` \|", docs, re.M)
    assert {"CNI", "SCENARIOS", "KORB_SCENARIOS", "HEALTH_TIMEOUT", "VERIFY_TIMEOUT", "RECHECK_TIMEOUT",
            "GATE_SETTLE_TIMEOUT", "KORB_NO_INSTALL", "KORB_BIN_DIR", "KIND_VERSION", "CILIUM_CLI_VERSION",
            "CILIUM_VERSION"} <= set(names)
    for n in names:
        assert n in QS + BOOT + MAKEFILE, n


def test_readme_flags_match_the_script():
    docs = readme_section("Quick start options")
    documented = set(re.findall(r"`(--[a-z-]+)", docs))
    parsed = set(re.findall(r"^\s+(--[a-z-]+)(?:=\*)?[ )]", QS, re.M)) | set(re.findall(r"^\s+(--[a-z-]+)=\*\)", QS, re.M))
    assert documented == {"--scenarios", "--with-failures", "--cni"}
    assert parsed == documented
    for flag in documented:
        assert flag in QS.split("usage() {")[1].split("\nEOF\n")[0]


def test_readme_pins_match_the_script_defaults():
    pins = dict(re.findall(r'^(\w+_VERSION)="\$\{\w+:-([^}]+)\}"', BOOT, re.M))
    assert pins == {"KIND_VERSION": "v0.27.0", "CILIUM_CLI_VERSION": "v0.20.3", "CILIUM_VERSION": "1.19.11"}
    for name, value in pins.items():
        assert re.search(rf"\| `{name}` \| `{re.escape(value)}` \|", README), name
    assert "--version 1.19.11" in README and "cilium-cli v0.20.3" in README


def test_readme_header_and_untouched_sections_are_intact():
    assert README.lstrip().startswith('<h1 align="center">korb</h1>\n')
    assert '  <img src="assets/korb-logo.webp" width="384" alt="korb">' in README
    for heading in ("## How it works", "### Design guarantees", "## Commands", "## Configuration", "## Layers",
                    "## Writing rules", "## Writing probes", "## Validation", "## POC scenarios",
                    "## Repository layout"):
        assert re.search(rf"^{heading}$", README, re.M), heading


def test_readme_documents_cilium_wsl2_and_hubble():
    for needle in ("make cilium", "CNI=cilium", "wsl --update", "uname -r", "5.10", "cilium hubble ui",
                   "cilium hubble port-forward", "kindnet", "HEALTH GATE FAILED", "NOT SELECTED", "NOT RUN",
                   "poc/healthgate.py", "baseline/baseline.yaml", "kind-config-cilium.yaml"):
        assert needle in README, needle


def test_readme_layout_lists_files_that_exist():
    block = readme_section("Repository layout")
    for rel in ("quickstart.sh", "kind-bootstrap.sh", "healthgate.py", "kind-config.yaml",
                "kind-config-cilium.yaml", "baseline/baseline.yaml"):
        assert rel in block
        assert (ROOT / "poc" / rel).is_file()


# ------------------------------------------------------------------------------ shell quality

@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_bash_syntax_and_mode(script):
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0
    assert script.stat().st_mode & 0o111
    assert script.read_text().startswith("#!/usr/bin/env bash")


def test_scripts_are_shellcheck_clean():
    import shutil
    exe = shutil.which("shellcheck") or str(ROOT / ".venv" / "bin" / "shellcheck")
    assert Path(exe).exists(), "shellcheck is missing: run `pip install shellcheck-py` (it is in the dev extras)"
    r = subprocess.run([exe, *map(str, SCRIPTS)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
