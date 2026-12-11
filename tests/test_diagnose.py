import copy
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from korb.cli import app
from korb.diagnose import detect_provider, diagnose, parse_version, rule_applies
from korb.fetch import FakeBackend
from korb.validate import validate

from conftest import EXAMPLES

CLUSTER = Path(__file__).parent / "fixtures" / "cluster"
runner = CliRunner()


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    import shutil
    root = tmp_path_factory.mktemp("repo")
    shutil.copytree(EXAMPLES, root / "examples")
    return validate(root / "examples" / "korb.json", use_cache=False)


def run(loaded, name, **kw):
    backend = FakeBackend.from_file(CLUSTER / f"{name}.json")
    return diagnose(backend, loaded.rules, loaded.probes, **kw)


def test_healthy_cluster_has_no_findings(loaded):
    res = run(loaded, "healthy")
    assert res.findings == [] and res.errors == []
    assert res.provider == "kind" and res.k8s_version == "v1.29.2"


def test_broken_cluster_finds_all_five_scenarios(loaded):
    res = run(loaded, "broken")
    assert {(f.rule_id, f.target["namespace"], f.target["name"]) for f in res.findings} == {
        ("image-pull-not-found", "s1", "imgpull"), ("missing-configmap", "s2", "cfg"),
        ("unschedulable-insufficient-resources", "s3", "big"),
        ("no-endpoints-selector-mismatch", "s4", "web"), ("oomkilled-limit-too-low", "s5", "oom")}
    assert res.errors == []
    f = next(f for f in res.findings if f.rule_id == "image-pull-not-found")
    assert f.severity == "critical"          # team layer override
    assert "ev" in f.evidence["image_not_found_event"]
    assert res.findings[0].severity == "critical"   # sorted most severe first


def test_namespace_filter(loaded):
    res = run(loaded, "broken", namespace="s2")
    assert [f.rule_id for f in res.findings] == ["missing-configmap"]


def test_disabled_rule_skipped(loaded):
    rules = copy.deepcopy(loaded.rules)
    rules["missing-configmap"].data["enabled"] = False
    res = diagnose(FakeBackend.from_file(CLUSTER / "broken.json"), rules, loaded.probes)
    assert "missing-configmap" not in {f.rule_id for f in res.findings}


def test_confirm_must_hold(loaded):
    data = json.loads((CLUSTER / "broken.json").read_text())
    data["objects"]["v1/Event"] = [e for e in data["objects"]["v1/Event"] if e["involvedObject"]["name"] != "cfg"]
    res = diagnose(FakeBackend(data), loaded.rules, loaded.probes)
    assert "missing-configmap" not in {f.rule_id for f in res.findings}


def test_provider_values_override(loaded):
    assert run(loaded, "healthy", values={"provider": "eks"}).provider == "eks"


def test_probe_errors_are_reported_not_fatal(loaded):
    data = json.loads((CLUSTER / "healthy.json").read_text())
    for p in data["objects"]["v1/Pod"]:
        del p["spec"]            # memory_limit_set / oom probes touch spec; healthy pod still fine
    res = diagnose(FakeBackend(data), loaded.rules, loaded.probes)
    assert res.findings == []


def test_secret_values_not_in_evidence(loaded):
    data = json.loads((CLUSTER / "broken.json").read_text())
    data["objects"]["v1/Pod"][0]["spec"]["containers"][0]["env"] = [{"name": "API_TOKEN", "value": "s3cr3t-value"}]
    res = diagnose(FakeBackend(data), loaded.rules, loaded.probes)
    assert "s3cr3t-value" not in json.dumps(res.to_dict())


@pytest.mark.parametrize("pid,labels,expected", [
    ("kind://docker/x/n", {}, "kind"), ("docker:////workload-01-md-0-abc", {}, "capd"),
    ("aws:///us-east-1a/i-1", {}, "eks"),
    ("azure:///subscriptions/x", {}, "aks"), ("gce://p/z/n", {}, "gke"),
    ("", {"eks.amazonaws.com/nodegroup": "g"}, "eks"),
    ("", {"kubernetes.azure.com/cluster": "c"}, "aks"),
    ("", {"cloud.google.com/gke-nodepool": "p"}, "gke"), ("", {}, "generic")])
def test_detect_provider(pid, labels, expected):
    assert detect_provider([{"spec": {"providerID": pid}, "metadata": {"labels": labels}}], "") == expected
    assert detect_provider([], "") == "generic"


def test_parse_version():
    assert parse_version("v1.29.4-eks-abc") == (1, 29, 4)
    assert parse_version("1.25") == (1, 25)
    with pytest.raises(ValueError):
        parse_version("junk")


def test_scope_filtering():
    fb = FakeBackend({"objects": {"v1/Pod": []}})
    rule = lambda **s: {"enabled": True, "scope": s}
    v = (1, 29, 2)
    assert rule_applies(rule(), "kind", v, fb, [])
    assert not rule_applies(rule(providers=["eks"]), "kind", v, fb, [])
    assert rule_applies(rule(providers=["eks", "kind"]), "kind", v, fb, [])
    assert not rule_applies(rule(k8s_min="1.30"), "kind", v, fb, [])
    assert rule_applies(rule(k8s_min="1.29"), "kind", v, fb, [])
    assert not rule_applies(rule(k8s_max="1.28"), "kind", v, fb, [])
    assert rule_applies(rule(k8s_max="1.29"), "kind", v, fb, [])
    assert rule_applies(rule(requires=["coredns"]), "kind", v, fb, ["coredns"])
    assert not rule_applies(rule(requires=["coredns"]), "kind", v, fb, [])
    assert rule_applies(rule(requires=["v1/Pod"]), "kind", v, fb, [])
    assert not rule_applies(rule(requires=["v1/Gone"]), "kind", v, fb, [])
    assert not rule_applies({"enabled": False}, "kind", v, fb, [])


def test_cli_diagnose_json(examples):
    r = runner.invoke(app, ["diagnose", "--json", "--config", str(examples / "korb.json"),
                            "--fixture", str(CLUSTER / "broken.json")])
    assert r.exit_code == 0, r.output
    out = json.loads(r.stdout)
    assert out["provider"] == "kind"
    assert {f["rule"] for f in out["findings"]} >= {"no-endpoints-selector-mismatch", "oomkilled-limit-too-low"}


def test_cli_diagnose_healthy_text_and_namespace(examples):
    base = ["diagnose", "--config", str(examples / "korb.json")]
    r = runner.invoke(app, base + ["--fixture", str(CLUSTER / "healthy.json")])
    assert r.exit_code == 0 and "No findings." in r.stdout
    r = runner.invoke(app, base + ["--fixture", str(CLUSTER / "broken.json"), "-n", "s3"])
    assert "unschedulable-insufficient-resources" in r.stdout and "missing-configmap" not in r.stdout


def test_cli_diagnose_validates_first(broken):
    d = broken("bad_severity")
    r = runner.invoke(app, ["diagnose", "--config", str(d / "korb.json"), "--fixture", str(CLUSTER / "healthy.json")])
    assert r.exit_code == 2 and "severity" in r.output


def test_cli_diagnose_never_prints_resolved_secret(examples, monkeypatch):
    monkeypatch.setenv("KORB_TOKEN", "tok-abcdef-123456")
    r = runner.invoke(app, ["diagnose", "--json", "--config", str(examples / "korb.json"),
                            "--fixture", str(CLUSTER / "broken.json")])
    assert r.exit_code == 0 and "tok-abcdef-123456" not in r.output
