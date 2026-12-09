"""The shipped examples/ must validate and show the merge features working."""
from korb.validate import validate
from conftest import EXAMPLES


def result():
    return validate(EXAMPLES / "korb.json", use_cache=False)


def test_examples_validate():
    r = result()
    assert len(r.rules) == 5 and len(r.probes) == 10
    assert {l.name: l.priority for l in r.layers} == {"builtin": 0, "team-platform": 200}


def test_team_layer_overrides_builtin_fields():
    rule = result().rules["image-pull-not-found"]
    assert rule.data["severity"] == "critical"                          # builtin said "high"
    assert rule.data["fix"].startswith("Fix the image tag")             # replaced
    assert rule.data["title"] == "Image or tag not found"               # inherited
    assert rule.data["tags"] == ["workload", "image", "team-platform", "paging"]   # union
    assert rule.data["refs"][0].startswith("https://kubernetes.io")     # union keeps builtin first
    assert rule.data["confirm"] == ["image_not_found_event"]
    assert "notes" not in rule.data                                     # team set it to null
    assert rule.data["scope"] == {"providers": [], "k8s_min": "", "k8s_max": "", "requires": []}


def test_provenance_points_at_real_layer_file_line():
    rule = result().rules["image-pull-not-found"]
    sev = rule.trace["severity"][-1]
    assert sev.layer == "team-platform"
    assert sev.file == EXAMPLES / "layers/team/rules.d/overrides.jsonl" and sev.line == 1
    title = rule.trace["title"][-1]
    assert title.layer == "builtin"
    assert title.file == EXAMPLES / "layers/builtin/rules.d/workloads.jsonl" and title.line == 1
    assert [s.layer for s in rule.trace["tags"]] == ["builtin", "team-platform"]


def test_probe_partial_override_merges_into_builtin_probe():
    p = result().probes["pod_oomkilled"]
    assert p.data["notes"].startswith("Team layer")
    assert "OOMKilled" in p.data["expr"]


def test_second_team_override_adds_tag_only():
    rule = result().rules["oomkilled-limit-too-low"]
    assert rule.data["severity"] == "medium" and rule.data["tags"][-1] == "capacity"
