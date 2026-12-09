import pytest

from korb.errors import ValidationError
from korb.loader import Row
from korb.merge import LayerRows, merge_layers, strategy_for
from korb.schemas import load_schema
from pathlib import Path

RULE = load_schema("rule")


def layer(name, prio, *rows):
    f = Path(f"/x/{name}.jsonl")
    return LayerRows(name, prio, [Row(r, f, i) for i, r in enumerate(rows, start=1)])


BASE = {"id": "r", "severity": "low", "title": "T", "tags": ["a", "b"], "confirm": ["p1", "p2"],
        "refs": ["u1"], "scope": {"providers": ["eks"], "requires": ["x"], "k8s_min": "1.25"},
        "match": {"kind": "Pod", "probe": "p1"}, "notes": "base"}


def test_strategies_come_from_schema():
    assert strategy_for(RULE, ["tags"]) == "union"
    assert strategy_for(RULE, ["refs"]) == "union"
    assert strategy_for(RULE, ["scope", "providers"]) == "union"
    assert strategy_for(RULE, ["scope", "requires"]) == "union"
    assert strategy_for(RULE, ["confirm"]) == "replace"
    assert strategy_for(load_schema("probe"), ["fetch"]) == "replace"
    assert strategy_for(RULE, ["no", "such"]) == "replace"


def test_higher_priority_wins_regardless_of_input_order():
    hi = layer("hi", 200, {"id": "r", "severity": "critical"})
    lo = layer("lo", 0, BASE)
    for order in ([hi, lo], [lo, hi]):
        assert merge_layers(order, RULE)["r"].data["severity"] == "critical"


def test_deep_merge_objects_and_array_strategies():
    over = layer("hi", 200, {"id": "r", "tags": ["b", "c"], "confirm": ["p9"],
                             "scope": {"providers": ["gke"], "k8s_max": "1.30"},
                             "match": {"probe": "p2"}})
    m = merge_layers([layer("lo", 0, BASE), over], RULE)["r"].data
    assert m["tags"] == ["a", "b", "c"]                      # union, order kept, no dupes
    assert m["confirm"] == ["p9"]                            # replace
    assert m["scope"] == {"providers": ["eks", "gke"], "requires": ["x"], "k8s_min": "1.25", "k8s_max": "1.30"}
    assert m["match"] == {"kind": "Pod", "probe": "p2"}      # deep merge keeps kind


def test_null_deletes_field_and_nested_field():
    over = layer("hi", 200, {"id": "r", "notes": None, "scope": {"k8s_min": None}, "refs": None})
    res = merge_layers([layer("lo", 0, BASE), over], RULE)["r"]
    assert "notes" not in res.data and "refs" not in res.data
    assert "k8s_min" not in res.data["scope"]
    assert "notes" not in res.trace and "scope.k8s_min" not in res.trace


def test_disable_row_keeps_rule_but_flags_disabled():
    over = layer("hi", 200, {"id": "r", "enabled": False})
    res = merge_layers([layer("lo", 0, BASE), over], RULE)["r"]
    assert res.data["enabled"] is False and res.data["title"] == "T"


def test_trace_records_layer_file_line_per_field():
    over = layer("hi", 200, {"id": "x"}, {"id": "r", "severity": "high", "tags": ["c"]})
    res = merge_layers([layer("lo", 0, BASE), over], RULE)["r"]
    sev = res.trace["severity"][-1]
    assert (sev.layer, sev.file, sev.line) == ("hi", Path("/x/hi.jsonl"), 2)
    assert res.trace["title"][-1].layer == "lo" and res.trace["title"][-1].line == 1
    assert [s.layer for s in res.trace["tags"]] == ["lo", "hi"]      # union: both contributed
    assert res.trace["scope.providers"][-1].layer == "lo"
    assert res.trace["match.kind"][-1].layer == "lo"


def test_same_priority_same_field_conflicts():
    a = layer("a", 200, {"id": "r", "severity": "low"})
    b = layer("b", 200, {"id": "r", "severity": "high"})
    with pytest.raises(ValidationError) as ei:
        merge_layers([a, b], RULE)
    e = ei.value
    assert (e.file, e.line, e.field) == (Path("/x/b.jsonl"), 1, "severity")


def test_same_priority_different_fields_is_fine():
    a = layer("a", 200, {"id": "r", "severity": "low"})
    b = layer("b", 200, {"id": "r", "notes": "n"})
    d = merge_layers([layer("lo", 0, BASE), a, b], RULE)["r"].data
    assert d["severity"] == "low" and d["notes"] == "n"


def test_same_priority_nested_field_conflict_names_dotted_path():
    a = layer("a", 200, {"id": "r", "match": {"probe": "p1"}})
    b = layer("b", 200, {"id": "r", "match": {"probe": "p2"}})
    with pytest.raises(ValidationError) as ei:
        merge_layers([a, b], RULE)
    assert ei.value.field == "match.probe"


def test_different_ids_at_same_priority_do_not_conflict():
    a = layer("a", 200, {"id": "r1", "severity": "low"})
    b = layer("b", 200, {"id": "r2", "severity": "low"})
    assert set(merge_layers([a, b], RULE)) == {"r1", "r2"}


def test_probe_fetch_replaces():
    probe = load_schema("probe")
    lo = layer("lo", 0, {"id": "p", "fetch": [{"as": "a", "action": "get"}, {"as": "b", "action": "get"}]})
    hi = layer("hi", 100, {"id": "p", "fetch": [{"as": "c", "action": "list"}]})
    assert merge_layers([lo, hi], probe)["p"].data["fetch"] == [{"as": "c", "action": "list"}]
