"""A throw-away copy of the repo with recording stub tools first on PATH (see stub_cluster.py).

Everything runs inside tmp_path: the scripts, Makefile and examples are copied, `.venv/bin` holds
stubs, and PATH starts with the stub dir and a guard dir that blocks sudo/apt/dnf/snap.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from conftest import ROOT
import stub_cluster

TESTS = Path(__file__).resolve().parent


def _write_tool(path: Path, tool: str) -> None:
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(TESTS)!r})\n"
                    f"import stub_cluster\nsys.exit(stub_cluster.main({tool!r}))\n")
    path.chmod(0o755)


class Sandbox:
    def __init__(self, tmp_path: Path, with_cilium_cli: bool = True, **knobs):
        self.base = tmp_path
        self.root = tmp_path / "korb"
        self.bin = tmp_path / "bin"
        self.guard = tmp_path / "guard"
        self.log = tmp_path / "calls.log"
        self.state_file = tmp_path / "state.json"
        shutil.copytree(ROOT / "poc", self.root / "poc", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "examples", self.root / "examples")
        shutil.copy(ROOT / "Makefile", self.root / "Makefile")
        for d in (self.bin, self.guard, self.root / ".venv" / "bin"):
            d.mkdir(parents=True)
        tools = ["kubectl", "kind", "docker", "curl"] + (["cilium"] if with_cilium_cli else [])
        for t in tools:
            _write_tool(self.bin / t, t)
        for t in ("sudo", "apt", "apt-get", "dnf", "snap"):
            _write_tool(self.guard / t, t)
        vbin = self.root / ".venv" / "bin"
        _write_tool(vbin / "korb", "korb")
        _write_tool(vbin / "pip", "pip")
        (vbin / "python").symlink_to(sys.executable)
        self.log.write_text("")
        self.set_state(stub_cluster.initial_state(**knobs))

    # ---- state
    def state(self) -> dict:
        return json.loads(self.state_file.read_text())

    def set_state(self, state: dict) -> None:
        self.state_file.write_text(json.dumps(state))

    def update(self, **knobs) -> None:
        s = self.state()
        s.update(knobs)
        self.set_state(s)

    # ---- running
    def env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("KORB_", "CNI", "SCENARIOS", "HEALTH_", "VERIFY_", "RECHECK_", "GATE_"))}
        env.update({
            "PATH": f"{self.bin}:{self.guard}:{os.environ['PATH']}",
            "KORB_NO_INSTALL": "1",
            "KORB_STUB_STATE": str(self.state_file),
            "KORB_STUB_LOG": str(self.log),
            "KORB_POLL_INTERVAL": "0.05",
            "VERIFY_TIMEOUT": "3", "HEALTH_TIMEOUT": "3", "GATE_SETTLE_TIMEOUT": "1",
            "RECHECK_TIMEOUT": "1", "PYTHON": sys.executable,
        })
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def run(self, *args, script="poc/quickstart.sh", timeout=120, **env) -> subprocess.CompletedProcess:
        return subprocess.run([str(self.root / script), *args], capture_output=True, text=True,
                              env=self.env(**env), timeout=timeout, cwd=self.root)

    def make(self, *args, timeout=120, **env) -> subprocess.CompletedProcess:
        return subprocess.run(["make", "--no-print-directory", *args], capture_output=True, text=True,
                              env=self.env(**env), timeout=timeout, cwd=self.root)

    # ---- the call log
    def calls(self) -> list[str]:
        return [l for l in self.log.read_text().splitlines() if l]

    def find(self, pattern: str, start: int = 0) -> int:
        """Index of the first logged call at or after start containing pattern, else -1."""
        for i, line in enumerate(self.calls()[start:], start):
            if pattern in line:
                return i
        return -1

    def indices(self, pattern: str) -> list[int]:
        return [i for i, line in enumerate(self.calls()) if pattern in line]

    def break_applies(self) -> list[int]:
        """Indices of every `kubectl apply -f .../break.yaml`."""
        return [i for i, line in enumerate(self.calls()) if "apply -f" in line and "break.yaml" in line]

    def applied_scenarios(self) -> list[str]:
        """Scenario directory names, in the order their break.yaml was applied."""
        return [Path(self.calls()[i].split("apply -f ")[1]).parent.name for i in self.break_applies()]
