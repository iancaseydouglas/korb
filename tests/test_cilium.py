"""Cilium opt-in: kind configs, pinned installers (fake curl), CNI checks, command order."""
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

from conftest import ROOT
from sandbox import Sandbox, TESTS, _write_tool
import stub_cluster  # noqa: F401  (ensures the module imports cleanly)

BOOT = ROOT / "poc" / "kind-bootstrap.sh"
BASE_CFG = ROOT / "poc" / "kind-config.yaml"
CILIUM_CFG = ROOT / "poc" / "kind-config-cilium.yaml"

PINNED_CILIUM_AMD64 = "b987ad0d195310d3fc96553aa7bcd41d1e97b64713ecdfee3eb48dd27e1ec7d7"
PINNED_CILIUM_ARM64 = "fa1bd66b407ec205e88746fc0b17590a247f255bf71bb9dfb0008b14d158f68d"
PINNED_KIND_AMD64 = "a6875aaea358acf0ac07786b1a6755d08fd640f4c79b7a2e46681cc13f49a04b"


# ------------------------------------------------------------------------------ kind configs

def load(p):
    return yaml.safe_load(p.read_text())


@pytest.mark.parametrize("path", [BASE_CFG, CILIUM_CFG])
def test_both_configs_share_nodes_and_port_mappings(path):
    cfg = load(path)
    assert cfg["name"] == "korb-poc"
    assert [n["role"] for n in cfg["nodes"]] == ["control-plane", "worker", "worker"]
    ports = {(m["hostPort"], m["containerPort"], m["protocol"]) for m in cfg["nodes"][0]["extraPortMappings"]}
    assert ports == {(80, 80, "TCP"), (443, 443, "TCP")}
    assert "ingress-ready=true" in cfg["nodes"][0]["kubeadmConfigPatches"][0]


def test_kindnet_config_keeps_the_default_cni_and_kube_proxy():
    cfg = load(BASE_CFG)
    assert "networking" not in cfg


def test_cilium_config_disables_default_cni_and_kube_proxy():
    net = load(CILIUM_CFG)["networking"]
    assert net == {"disableDefaultCNI": True, "kubeProxyMode": "none"}


def test_configs_differ_only_in_the_networking_block():
    base, cil = load(BASE_CFG), load(CILIUM_CFG)
    cil.pop("networking")
    assert cil == base


@pytest.mark.parametrize("cni,expected", [("kindnet", "kind-config.yaml"), ("cilium", "kind-config-cilium.yaml")])
def test_bootstrap_picks_the_config_for_the_cni(cni, expected):
    r = subprocess.run([str(BOOT), "config"], capture_output=True, text=True, env={**os.environ, "CNI": cni})
    assert r.returncode == 0 and r.stdout.strip() == str(ROOT / "poc" / expected)


# ------------------------------------------------------------------------------ installers

def make_tar(path: Path, content=b"#!/bin/sh\necho fake-cilium\n"):
    with tarfile.open(path, "w:gz") as tf:
        info = tarfile.TarInfo("cilium")
        info.size, info.mode = len(content), 0o755
        tf.addfile(info, io.BytesIO(content))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Rig:
    """PATH with a fake curl/uname and a blocking sudo; installs land in a tmp KORB_BIN_DIR."""

    def __init__(self, tmp_path, arch="x86_64"):
        self.tmp = tmp_path
        self.bin, self.guard, self.dest = tmp_path / "fb", tmp_path / "gd", tmp_path / "dest"
        self.map_file, self.log = tmp_path / "map.json", tmp_path / "log"
        for d in (self.bin, self.guard, self.dest):
            d.mkdir()
        _write_tool(self.bin / "curl", "fakecurl")
        _write_tool(self.bin / "uname", "uname")
        for t in ("sudo", "apt", "apt-get", "dnf", "snap"):
            _write_tool(self.guard / t, t)
        self.map, self.arch = {}, arch
        self.log.write_text("")

    def serve(self, url, data: bytes | str):
        f = self.tmp / f"blob{len(self.map)}"
        f.write_bytes(data if isinstance(data, bytes) else data.encode())
        self.map[url] = {"file": str(f)}

    def install(self, tool, **env):
        self.map_file.write_text(json.dumps(self.map))
        e = {k: v for k, v in os.environ.items() if not k.startswith(("KORB_", "CILIUM", "KIND", "KUBECTL"))}
        e.update({"PATH": f"{self.bin}:{self.guard}:{os.environ['PATH']}", "KORB_NO_INSTALL": "0",
                  "KORB_BIN_DIR": str(self.dest), "KORB_FAKE_CURL_MAP": str(self.map_file),
                  "KORB_STUB_LOG": str(self.log), "KORB_STUB_STATE": str(self.tmp / "unused"),
                  "KORB_FAKE_UNAME_M": self.arch})
        e.update(env)
        return subprocess.run([str(BOOT), "install", tool], capture_output=True, text=True, env=e)

    def curl_urls(self):
        return [l.split(" ", 1)[1] for l in self.log.read_text().splitlines() if l.startswith("curl ")]

    def sudo_called(self):
        return "GUARD sudo" in self.log.read_text()


CILIUM_URL = "https://github.com/cilium/cilium-cli/releases/download/{v}/cilium-linux-{a}.tar.gz"


@pytest.mark.parametrize("uname,arch", [("x86_64", "amd64"), ("aarch64", "arm64")])
def test_cilium_cli_install_success(tmp_path, uname, arch):
    rig = Rig(tmp_path, uname)
    tar = tmp_path / "c.tgz"
    digest = make_tar(tar)
    rig.serve(CILIUM_URL.format(v="v9.9.9", a=arch), tar.read_bytes())
    r = rig.install("cilium", CILIUM_CLI_VERSION="v9.9.9", CILIUM_CLI_SHA256=digest)
    assert r.returncode == 0, r.stderr
    exe = rig.dest / "cilium"
    assert exe.is_file() and exe.stat().st_mode & stat.S_IXUSR
    assert subprocess.run([str(exe)], capture_output=True, text=True).stdout.strip() == "fake-cilium"
    assert rig.curl_urls() == [CILIUM_URL.format(v="v9.9.9", a=arch)]
    assert "checksum ok" in r.stderr
    assert not rig.sudo_called()          # the target dir is writable, so no sudo


@pytest.mark.parametrize("uname,arch,pinned", [("x86_64", "amd64", PINNED_CILIUM_AMD64),
                                               ("aarch64", "arm64", PINNED_CILIUM_ARM64)])
def test_cilium_cli_default_version_is_checked_against_the_pinned_checksum(tmp_path, uname, arch, pinned):
    rig = Rig(tmp_path, uname)
    tar = tmp_path / "c.tgz"
    actual = make_tar(tar)
    rig.serve(CILIUM_URL.format(v="v0.20.3", a=arch), tar.read_bytes())
    r = rig.install("cilium")
    assert r.returncode != 0
    assert f"expected: {pinned}" in r.stderr and f"actual:   {actual}" in r.stderr
    assert list(rig.dest.iterdir()) == []


def test_cilium_cli_checksum_mismatch_installs_nothing(tmp_path):
    rig = Rig(tmp_path)
    tar = tmp_path / "c.tgz"
    actual = make_tar(tar)
    rig.serve(CILIUM_URL.format(v="v9.9.9", a="amd64"), tar.read_bytes())
    wrong = "0" * 64
    r = rig.install("cilium", CILIUM_CLI_VERSION="v9.9.9", CILIUM_CLI_SHA256=wrong)
    assert r.returncode != 0
    assert "checksum mismatch" in r.stderr and wrong in r.stderr and actual in r.stderr
    assert list(rig.dest.iterdir()) == []


def test_cilium_cli_unpinned_version_without_checksum_is_refused(tmp_path):
    rig = Rig(tmp_path)
    r = rig.install("cilium", CILIUM_CLI_VERSION="v9.9.9")
    assert r.returncode != 0 and "no pinned checksum" in r.stderr and "CILIUM_CLI_SHA256" in r.stderr
    assert rig.curl_urls() == [] and list(rig.dest.iterdir()) == []


@pytest.mark.parametrize("tool", ["cilium", "kind", "kubectl"])
def test_unsupported_arch_errors_before_any_download(tmp_path, tool):
    rig = Rig(tmp_path, "riscv64")
    r = rig.install(tool)
    assert r.returncode != 0 and "unsupported CPU architecture 'riscv64'" in r.stderr
    assert rig.curl_urls() == [] and list(rig.dest.iterdir()) == []


@pytest.mark.parametrize("tool,word", [("cilium", "cilium"), ("kind", "kind"), ("kubectl", "kubectl")])
def test_no_install_flag_refuses(tmp_path, tool, word):
    rig = Rig(tmp_path)
    r = rig.install(tool, KORB_NO_INSTALL="1")
    assert r.returncode != 0
    assert "KORB_NO_INSTALL=1 forbids installing it" in r.stderr and word in r.stderr
    assert rig.curl_urls() == [] and list(rig.dest.iterdir()) == []


KIND_URL = "https://kind.sigs.k8s.io/dl/{v}/kind-linux-{a}"
BIN = b"#!/bin/sh\necho fake-binary\n"


def test_kind_install_uses_published_checksum_for_other_versions(tmp_path):
    rig = Rig(tmp_path)
    rig.serve(KIND_URL.format(v="v9.9.9", a="amd64"), BIN)
    rig.serve(KIND_URL.format(v="v9.9.9", a="amd64") + ".sha256sum", f"{sha(BIN)}  kind-linux-amd64\n")
    r = rig.install("kind", KIND_VERSION="v9.9.9")
    assert r.returncode == 0, r.stderr
    assert (rig.dest / "kind").read_bytes() == BIN
    assert KIND_URL.format(v="v9.9.9", a="amd64") + ".sha256sum" in rig.curl_urls()


def test_kind_arm64_default_version_downloads_published_checksum(tmp_path):
    rig = Rig(tmp_path, "aarch64")
    rig.serve(KIND_URL.format(v="v0.27.0", a="arm64"), BIN)
    rig.serve(KIND_URL.format(v="v0.27.0", a="arm64") + ".sha256sum", f"{sha(BIN)}  kind-linux-arm64\n")
    r = rig.install("kind")
    assert r.returncode == 0, r.stderr
    assert rig.curl_urls() == [KIND_URL.format(v="v0.27.0", a="arm64"),
                               KIND_URL.format(v="v0.27.0", a="arm64") + ".sha256sum"]


def test_kind_amd64_default_version_uses_the_pinned_checksum_without_a_second_download(tmp_path):
    rig = Rig(tmp_path)
    rig.serve(KIND_URL.format(v="v0.27.0", a="amd64"), BIN)
    r = rig.install("kind")
    assert r.returncode != 0
    assert f"expected: {PINNED_KIND_AMD64}" in r.stderr and f"actual:   {sha(BIN)}" in r.stderr
    assert rig.curl_urls() == [KIND_URL.format(v="v0.27.0", a="amd64")]
    assert list(rig.dest.iterdir()) == []


def test_kind_checksum_mismatch_installs_nothing(tmp_path):
    rig = Rig(tmp_path, "aarch64")
    rig.serve(KIND_URL.format(v="v0.27.0", a="arm64"), BIN)
    rig.serve(KIND_URL.format(v="v0.27.0", a="arm64") + ".sha256sum", "f" * 64 + "  kind-linux-arm64\n")
    r = rig.install("kind")
    assert r.returncode != 0 and "checksum mismatch" in r.stderr
    assert list(rig.dest.iterdir()) == []


KUBECTL_BASE = "https://dl.k8s.io/release/v9.9.9/bin/linux/{a}/kubectl"


@pytest.mark.parametrize("uname,arch", [("x86_64", "amd64"), ("aarch64", "arm64")])
def test_kubectl_install_verifies_published_checksum(tmp_path, uname, arch):
    rig = Rig(tmp_path, uname)
    rig.serve("https://dl.k8s.io/release/stable.txt", "v9.9.9\n")
    rig.serve(KUBECTL_BASE.format(a=arch), BIN)
    rig.serve(KUBECTL_BASE.format(a=arch) + ".sha256", sha(BIN))       # kubectl's .sha256 holds only the hash
    r = rig.install("kubectl")
    assert r.returncode == 0, r.stderr
    assert (rig.dest / "kubectl").read_bytes() == BIN
    assert KUBECTL_BASE.format(a=arch) in rig.curl_urls()


def test_kubectl_checksum_mismatch_installs_nothing(tmp_path):
    rig = Rig(tmp_path)
    rig.serve("https://dl.k8s.io/release/stable.txt", "v9.9.9")
    rig.serve(KUBECTL_BASE.format(a="amd64"), BIN)
    rig.serve(KUBECTL_BASE.format(a="amd64") + ".sha256", "a" * 64)
    r = rig.install("kubectl")
    assert r.returncode != 0 and "checksum mismatch" in r.stderr and "a" * 64 in r.stderr
    assert list(rig.dest.iterdir()) == []


def test_kubectl_missing_checksum_file_is_a_failure_not_a_skip(tmp_path):
    rig = Rig(tmp_path)
    rig.serve("https://dl.k8s.io/release/stable.txt", "v9.9.9")
    rig.serve(KUBECTL_BASE.format(a="amd64"), BIN)
    r = rig.install("kubectl")
    assert r.returncode != 0 and list(rig.dest.iterdir()) == []


def test_installer_uses_sudo_only_when_the_target_dir_is_not_writable(tmp_path):
    assert os.geteuid() != 0
    rig = Rig(tmp_path)
    tar = tmp_path / "c.tgz"
    digest = make_tar(tar)
    rig.serve(CILIUM_URL.format(v="v9.9.9", a="amd64"), tar.read_bytes())
    rig.dest.chmod(0o555)
    try:
        r = rig.install("cilium", CILIUM_CLI_VERSION="v9.9.9", CILIUM_CLI_SHA256=digest)
    finally:
        rig.dest.chmod(0o755)
    assert rig.sudo_called()                      # the guard sudo refuses (exit 99), nothing is written
    assert r.returncode != 0 and list(rig.dest.iterdir()) == []


def test_existing_tool_is_not_reinstalled(tmp_path):
    rig = Rig(tmp_path)
    _write_tool(rig.bin / "cilium", "cilium")
    r = rig.install("cilium")
    assert r.returncode == 0 and rig.curl_urls() == []


# ------------------------------------------------------------------------------ CNI validation

@pytest.mark.parametrize("how", ["env", "flag", "flag-eq"])
def test_bad_cni_is_rejected_with_exit_2_before_any_cluster_call(tmp_path, how):
    sb = Sandbox(tmp_path)
    if how == "env":
        r = sb.run("up", CNI="calico")
    elif how == "flag":
        r = sb.run("up", "--cni", "calico")
    else:
        r = sb.run("up", "--cni=calico")
    assert r.returncode == 2
    assert "unsupported CNI 'calico'" in r.stderr and "kindnet" in r.stderr and "cilium" in r.stderr
    assert sb.calls() == []


def test_bootstrap_rejects_bad_cni_too(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("up", script="poc/kind-bootstrap.sh", CNI="weave")
    assert r.returncode == 2 and "unsupported CNI 'weave'" in r.stderr and sb.calls() == []


def test_make_rejects_bad_cni(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.make("up", "CNI=calico")
    assert r.returncode != 0 and "unsupported CNI 'calico'" in r.stderr and sb.calls() == []


def test_cni_flag_missing_value_is_a_usage_error(tmp_path):
    sb = Sandbox(tmp_path)
    for args in (["up", "--cni"], ["up", "--cni="], ["up", "--cni", "--scenarios"]):
        r = sb.run(*args)
        assert r.returncode == 64 and "--cni" in r.stderr
    assert sb.calls() == []


# ------------------------------------------------------------------------------ missing cilium-cli

def test_cilium_cli_is_required_only_for_cilium(tmp_path):
    sb = Sandbox(tmp_path, with_cilium_cli=False)
    ok = sb.run("prereqs")
    assert ok.returncode == 0, ok.stderr
    r = sb.run("prereqs", "--cni", "cilium")
    assert r.returncode != 0
    assert "cilium (cilium-cli) is not installed and KORB_NO_INSTALL=1 forbids installing it" in r.stderr
    assert not any(c.startswith("curl") for c in sb.calls())      # reported, not installed
    assert "GUARD" not in sb.log.read_text()


# ------------------------------------------------------------------------------ command sequence

def test_cilium_up_runs_the_exact_pinned_sequence(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("up", "--cni", "cilium")
    assert r.returncode == 0, r.stderr
    calls = sb.calls()
    wanted = ["kind create cluster", "cilium install", "cilium status --wait", "cilium hubble enable",
              "cilium status --wait", "kubectl --context kind-korb-poc wait --for=condition=Ready nodes"]
    pos, seq = 0, []
    for w in wanted:
        idx = sb.find(w, pos)
        assert idx >= 0, f"{w!r} missing or out of order in {calls}"
        seq.append(idx)
        pos = idx + 1
    assert seq == sorted(seq)
    assert str(ROOT / "poc") not in calls[seq[0]]                        # sandbox copy, not the repo
    assert calls[seq[0]].endswith("poc/kind-config-cilium.yaml")
    install = calls[seq[1]]
    assert install.startswith("cilium install --version 1.19.11 ")
    for flag in ("--set kubeProxyReplacement=true", "--set k8sServiceHost=korb-poc-control-plane",
                 "--set k8sServicePort=6443", "--set operator.replicas=1"):
        assert flag in install
    assert re.search(r"cilium status --wait --wait-duration \d+s", calls[seq[2]])
    assert sb.state()["cni"] == "cilium" and sb.state()["hubble"] is True
    assert sb.indices("cilium install") == [seq[1]]


def test_cilium_pins_can_be_overridden_by_environment(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("up", "--cni", "cilium", CILIUM_VERSION="1.19.99")
    assert r.returncode == 0
    assert "cilium install --version 1.19.99 " in "\n".join(sb.calls())


def test_script_pins_versions_and_checksums_at_the_top():
    text = BOOT.read_text()
    head = text[: text.index("log() {")]
    for pin in ('CILIUM_CLI_VERSION="${CILIUM_CLI_VERSION:-v0.20.3}"', 'CILIUM_VERSION="${CILIUM_VERSION:-1.19.11}"',
                'KIND_VERSION="${KIND_VERSION:-v0.27.0}"', PINNED_CILIUM_AMD64, PINNED_CILIUM_ARM64, PINNED_KIND_AMD64):
        assert pin in head


def test_kindnet_up_never_touches_cilium(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("up")
    assert r.returncode == 0, r.stderr
    assert sb.indices("cilium") == []
    assert sb.calls()[sb.find("kind create")].endswith("poc/kind-config.yaml")
    assert sb.state()["cni"] == "kindnet"


# ------------------------------------------------------------------------------ existing clusters

def test_rerun_with_same_cni_reuses_the_cluster_and_skips_installs(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.run("up", "--cni", "cilium").returncode == 0
    r = sb.run("up", "--cni", "cilium")
    assert r.returncode == 0, r.stderr
    assert len(sb.indices("kind create")) == 1
    assert len(sb.indices("cilium install")) == 1
    assert len(sb.indices("cilium hubble enable")) == 1
    second = sb.indices("cilium status")
    assert len(second) == 3                       # two on the first run, one wait on the re-run
    assert "skipping install" in r.stderr and "already exists" in r.stderr


def test_rerun_kindnet_is_idempotent(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.run("up").returncode == 0
    assert sb.run("up").returncode == 0
    assert len(sb.indices("kind create")) == 1


@pytest.mark.parametrize("first,second", [("kindnet", "cilium"), ("cilium", "kindnet")])
def test_cni_mismatch_on_existing_cluster_fails_loudly(tmp_path, first, second):
    sb = Sandbox(tmp_path)
    assert sb.run("up", "--cni", first).returncode == 0
    before = len(sb.calls())
    r = sb.run("up", "--cni", second)
    assert r.returncode == 1
    assert f"built with CNI '{first}'" in r.stderr and f"CNI={second} was requested" in r.stderr
    assert "make down" in r.stderr and f"retry with CNI={second}" in r.stderr
    new = sb.calls()[before:]
    assert not any(c.startswith(("cilium install", "kind create")) for c in new)
    assert sb.indices("kind create") != [] and len(sb.indices("kind create")) == 1


def test_detects_cni_from_the_cluster_itself(tmp_path):
    sb = Sandbox(tmp_path)
    sb.run("up", "--cni", "cilium")
    r = sb.run("cni", script="poc/kind-bootstrap.sh")
    assert r.returncode == 0 and r.stdout.strip() == "cilium"
    assert any("get daemonsets" in c for c in sb.calls())


def test_half_built_cilium_cluster_is_resumed_not_rejected(tmp_path):
    sb = Sandbox(tmp_path, clusters=["korb-poc"], cni="none")
    r = sb.run("up", "--cni", "cilium")
    assert r.returncode == 0, r.stderr
    assert sb.indices("cilium install") != [] and sb.indices("kind create") == []


def test_half_built_cluster_is_rejected_for_kindnet(tmp_path):
    sb = Sandbox(tmp_path, clusters=["korb-poc"], cni="none")
    r = sb.run("up")
    assert r.returncode == 1 and "built with CNI 'unknown'" in r.stderr


def test_cilium_health_requires_hubble_relay(tmp_path):
    sb = Sandbox(tmp_path, clusters=["korb-poc"], cni="cilium", hubble=False)
    r = sb.run("health", "--cni", "cilium")
    assert r.returncode != 0
    assert "HEALTH GATE FAILED" in r.stderr and "hubble-relay" in r.stderr
    assert sb.break_applies() == []
