"""The healthy baseline workload and the offline engine: zero findings, and no cross-talk with scenarios."""
import copy
import json
import shutil
from pathlib import Path

import pytest
import yaml

from korb.diagnose import diagnose
from korb.fetch import FakeBackend
from korb.validate import validate

from conftest import EXAMPLES, ROOT

CLUSTERS = Path(__file__).parent / "fixtures" / "clusters"
SCENARIOS_DIR = ROOT / "poc" / "scenarios"
SCENARIOS = sorted(p.name for p in SCENARIOS_DIR.iterdir() if p.is_dir())
BASELINE = ROOT / "poc" / "baseline" / "baseline.yaml"


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    root = tmp_path_factory.mktemp("repo")
    shutil.copytree(EXAMPLES, root / "examples")
    return validate(root / "examples" / "korb.json", use_cache=False)


def objects(name):
    return json.loads((CLUSTERS / f"{name}.json").read_text())


def add(data, *extras):
    data = copy.deepcopy(data)
    for extra in extras:
        for resource, items in objects(extra)["objects"].items():
            data["objects"].setdefault(resource, []).extend(copy.deepcopy(items))
    return data


def run(loaded, data, **kw):
    return diagnose(FakeBackend(data), loaded.rules, loaded.probes, **kw)


# ------------------------------------------------------------------------------ the manifest

@pytest.fixture(scope="module")
def docs():
    return list(yaml.safe_load_all(BASELINE.read_text()))


def of_kind(docs, kind):
    return [d for d in docs if d["kind"] == kind]


def test_baseline_has_exactly_one_of_each_object_in_its_own_namespace(docs):
    assert sorted(d["kind"] for d in docs) == ["ConfigMap", "Deployment", "Namespace", "Service"]
    assert of_kind(docs, "Namespace")[0]["metadata"]["name"] == "korb-baseline"
    for d in docs:
        if d["kind"] != "Namespace":
            assert d["metadata"]["namespace"] == "korb-baseline"


def test_baseline_deployment_is_healthy_by_construction(docs):
    dep = of_kind(docs, "Deployment")[0]
    assert dep["spec"]["replicas"] == 2
    tpl = dep["spec"]["template"]
    assert dep["spec"]["selector"]["matchLabels"].items() <= tpl["metadata"]["labels"].items()
    c = tpl["spec"]["containers"][0]
    assert c["image"] == "nginx:1.27"                      # pinned, and already used by the scenarios
    assert any("nginx:1.27" in (d.read_text()) for d in SCENARIOS_DIR.glob("*/break.yaml"))
    assert set(c["resources"]["requests"]) >= {"cpu", "memory"} and set(c["resources"]["limits"]) >= {"cpu", "memory"}
    assert c["readinessProbe"]["httpGet"]["port"] == 80


def test_baseline_configmap_is_actually_mounted(docs):
    cm = of_kind(docs, "ConfigMap")[0]
    spec = of_kind(docs, "Deployment")[0]["spec"]["template"]["spec"]
    vol = next(v for v in spec["volumes"] if "configMap" in v)
    assert vol["configMap"]["name"] == cm["metadata"]["name"]
    mount = spec["containers"][0]["volumeMounts"][0]
    assert mount["name"] == vol["name"] and "index.html" in cm["data"]


def test_baseline_service_selects_the_deployment_pods(docs):
    svc = of_kind(docs, "Service")[0]
    labels = of_kind(docs, "Deployment")[0]["spec"]["template"]["metadata"]["labels"]
    assert svc["spec"]["selector"].items() <= labels.items()
    assert svc["spec"]["ports"][0]["targetPort"] == of_kind(docs, "Deployment")[0]["spec"]["template"]["spec"]["containers"][0]["ports"][0]["containerPort"]


def test_baseline_does_not_use_a_scenario_namespace(docs):
    scenario_ns = {json.loads((d / "expected.json").read_text())["namespace"] for d in SCENARIOS_DIR.iterdir()}
    assert "korb-baseline" not in scenario_ns


# ------------------------------------------------------------------------------ zero findings

@pytest.mark.parametrize("fixture", ["healthy-baseline", "healthy-baseline-cilium"])
def test_healthy_cluster_with_baseline_has_zero_findings_of_any_severity(loaded, fixture):
    res = run(loaded, objects(fixture))
    assert res.errors == []
    assert res.findings == []
    assert res.provider == "kind"


def test_cilium_fixture_has_the_cilium_and_hubble_pods_and_no_kindnet():
    names = {p["metadata"]["name"] for p in objects("healthy-baseline-cilium")["objects"]["v1/Pod"]
             if p["metadata"]["namespace"] == "kube-system"}
    assert any(n.startswith("cilium-operator-") for n in names) and any(n.startswith("hubble-relay-") for n in names)
    assert any(n.startswith("cilium-") and len(n) == len("cilium-x7k2p") for n in names)
    assert not any(n.startswith(("kindnet", "kube-proxy")) for n in names)
    assert {p["metadata"]["name"] for p in objects("healthy-baseline")["objects"]["v1/Pod"]
            if p["metadata"]["namespace"] == "kube-system"} >= {"kindnet-4mx8z", "kube-proxy-k9x2m"}


@pytest.mark.parametrize("name", SCENARIOS)
@pytest.mark.parametrize("extras", [["baseline-objects"], ["baseline-objects", "cilium-objects"]], ids=["kindnet", "cilium"])
def test_each_broken_fixture_still_yields_exactly_its_finding_with_the_baseline_present(loaded, name, extras):
    exp = json.loads((SCENARIOS_DIR / name / "expected.json").read_text())
    res = run(loaded, add(objects(name), *extras))
    assert res.errors == []
    assert {f.rule_id for f in res.findings} == {exp["rule_id"]}
    assert {f.target["namespace"] for f in res.findings} == {exp["namespace"]}      # nothing from korb-baseline or kube-system
    assert exp["rule_id"] in {f.rule_id for f in run(loaded, add(objects(name), *extras), namespace=exp["namespace"]).findings}
    assert run(loaded, add(objects(name), *extras), namespace="korb-baseline").findings == []


def test_the_baseline_is_not_invisible_to_the_engine(loaded):
    """Negative control: break the baseline Service selector in the fixture and the engine must flag it."""
    data = objects("healthy-baseline")
    for svc in data["objects"]["v1/Service"]:
        if svc["metadata"]["namespace"] == "korb-baseline":
            svc["spec"]["selector"] = {"app": "nope"}
    for sl in data["objects"]["discovery.k8s.io/v1/EndpointSlice"]:
        if sl["metadata"]["namespace"] == "korb-baseline":
            sl["endpoints"] = []
    res = run(loaded, data)
    assert [(f.rule_id, f.target["namespace"]) for f in res.findings] == [("no-endpoints-selector-mismatch", "korb-baseline")]


def test_a_hubble_service_with_a_wrong_selector_would_be_flagged(loaded):
    data = objects("healthy-baseline-cilium")
    for svc in data["objects"]["v1/Service"]:
        if svc["metadata"]["name"] == "hubble-relay":
            svc["spec"]["selector"] = {"k8s-app": "nope"}
    for sl in data["objects"]["discovery.k8s.io/v1/EndpointSlice"]:
        if sl["metadata"]["name"].startswith("hubble-relay"):
            sl["endpoints"] = []
    res = run(loaded, data)
    assert [(f.rule_id, f.target["name"]) for f in res.findings] == [("no-endpoints-selector-mismatch", "hubble-relay")]
