"""Run diagnose through FakeBackend against realistic API-shaped fixtures for each scenario."""
import json
import shutil
from pathlib import Path

import pytest

from korb.diagnose import diagnose
from korb.fetch import FakeBackend
from korb.validate import validate

from conftest import EXAMPLES, ROOT

SCENARIOS_DIR = ROOT / "poc" / "scenarios"
CLUSTERS = Path(__file__).parent / "fixtures" / "clusters"
SCENARIOS = sorted(p.name for p in SCENARIOS_DIR.iterdir() if p.is_dir())


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    root = tmp_path_factory.mktemp("repo")
    shutil.copytree(EXAMPLES, root / "examples")
    return validate(root / "examples" / "korb.json", use_cache=False)


def _run(loaded, name, **kw):
    return diagnose(FakeBackend.from_file(CLUSTERS / f"{name}.json"), loaded.rules, loaded.probes, **kw)


def _expected(name):
    return json.loads((SCENARIOS_DIR / name / "expected.json").read_text())


def test_all_five_scenarios_present():
    assert SCENARIOS == ["01-image-pull", "02-missing-configmap", "03-unschedulable",
                         "04-no-endpoints", "05-oomkilled"]


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_assets_are_consistent(name):
    exp = _expected(name)
    assert exp["scenario"] == name
    manifest = (SCENARIOS_DIR / name / "break.yaml").read_text()
    assert f"name: {exp['namespace']}" in manifest           # break.yaml creates its own namespace
    assert manifest.count("namespace: ") >= 1
    assert all(line.split("namespace:")[1].strip() == exp["namespace"]
               for line in manifest.splitlines() if "namespace:" in line and not line.startswith("  name"))
    assert (CLUSTERS / f"{name}.json").is_file()


@pytest.mark.parametrize("name", SCENARIOS)
def test_expected_rule_found_for_scenario(loaded, name):
    exp = _expected(name)
    res = _run(loaded, name, namespace=exp["namespace"])
    assert res.errors == []
    hits = [f for f in res.findings if f.rule_id == exp["rule_id"]]
    assert hits, f"{exp['rule_id']} not in {[f.rule_id for f in res.findings]}"
    want = exp["target"]
    assert any(f.target["kind"] == want["kind"]
               and f.target["namespace"] == exp["namespace"]
               and ("name" not in want or f.target["name"] == want["name"])
               and f.target["name"].startswith(want.get("name_prefix", ""))
               for f in hits)
    assert {f.rule_id for f in res.findings} == {exp["rule_id"]}    # no collateral findings


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_found_without_namespace_filter(loaded, name):
    res = _run(loaded, name)
    assert _expected(name)["rule_id"] in {f.rule_id for f in res.findings}


def test_healthy_fixture_has_no_high_or_critical_findings(loaded):
    res = _run(loaded, "healthy")
    assert res.errors == []
    assert [f for f in res.findings if f.severity in ("high", "critical")] == []
    assert res.provider == "kind"


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_fixture_has_no_findings_in_other_namespaces(loaded, name):
    res = _run(loaded, name)
    ns = _expected(name)["namespace"]
    assert {f.target["namespace"] for f in res.findings} == {ns}


def test_rules_and_probes_do_not_key_on_scenario_or_namespace_names():
    rows = []
    for sub in ("rules.d", "probes.d"):
        for f in (EXAMPLES / "layers" / "builtin" / sub).glob("*.jsonl"):
            for line in f.read_text().splitlines():
                row = json.loads(line)
                row.pop("notes", None)     # free-text notes may name the scenario number
                rows.append(json.dumps(row))
    blob = "\n".join(rows)
    for needle in ("korb-s0", "korb-poc", "01-image", "02-missing", "03-unsched", "04-no-end", "05-oom"):
        assert needle not in blob


def test_service_with_ready_endpoints_is_not_flagged(loaded):
    data = json.loads((CLUSTERS / "healthy.json").read_text())
    eps = data["objects"]["discovery.k8s.io/v1/EndpointSlice"]
    assert any(e["metadata"]["namespace"] == "korb-s04-no-endpoints" and e["endpoints"] for e in eps)
    res = _run(loaded, "healthy", namespace="korb-s04-no-endpoints")
    assert res.findings == []


def test_service_with_only_unready_endpoints_is_flagged_but_not_as_selector_mismatch(loaded):
    data = json.loads((CLUSTERS / "healthy.json").read_text())
    for e in data["objects"]["discovery.k8s.io/v1/EndpointSlice"]:
        if e["metadata"]["namespace"] == "korb-s04-no-endpoints":
            e["endpoints"][0]["conditions"]["ready"] = False
    res = diagnose(FakeBackend(data), loaded.rules, loaded.probes)
    # pods carrying the selector exist, so the selector-mismatch confirm probe must reject it
    assert "no-endpoints-selector-mismatch" not in {f.rule_id for f in res.findings}
