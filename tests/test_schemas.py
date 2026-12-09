import json

import pytest
from jsonschema import Draft202012Validator

from korb.schemas import KINDS, load_schema, schema_errors, strip_nulls


@pytest.mark.parametrize("kind", KINDS)
def test_schema_is_valid_draft_2020_12(kind):
    s = load_schema(kind)
    assert s["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(s)


def test_rule_schema_declares_array_strategies():
    props = load_schema("rule")["properties"]
    assert props["tags"]["x-merge"] == "union"
    assert props["refs"]["x-merge"] == "union"
    assert props["scope"]["properties"]["providers"]["x-merge"] == "union"
    assert props["scope"]["properties"]["requires"]["x-merge"] == "union"
    assert props["confirm"]["x-merge"] == "replace"


def test_probe_schema_declares_fetch_replace():
    assert load_schema("probe")["properties"]["fetch"]["x-merge"] == "replace"


def test_every_array_field_declares_a_strategy():
    def walk(node, path=""):
        for k, v in node.get("properties", {}).items():
            if v.get("type") == "array" and not path.endswith("fetch"):
                assert "x-merge" in v, f"{path}{k}"
            walk(v, f"{path}{k}.")
    for kind in ("rule", "probe"):
        walk(load_schema(kind))


@pytest.mark.parametrize("bad", [
    {"schema_version": "1", "layers": ["a"], "values": {"x": 1}},
    {"schema_version": "1", "layers": ["a"], "values": 3},
    {"schema_version": "1", "layers": ["a"], "values": True},
    {"schema_version": "1", "layers": ["a"], "values": ["a", {"x": 1}]},
    {"schema_version": "1", "layers": ["a"], "values": "https://example.com/x"},
    {"schema_version": "1", "layers": ["a"], "values": "env:TOKEN"},
    {"schema_version": "1", "layers": [3]},
    {"schema_version": "1", "layers": "a"},
    {"schema_version": "1", "layers": ["a"], "token": "abc"},
])
def test_config_schema_rejects_non_pointers(bad):
    assert schema_errors("config", bad)


def test_config_schema_accepts_pointers():
    ok = {"schema_version": "1", "layers": ["a", "../b/c"], "values": "v", "secrets": "/abs/s", "cache_dir": ".korb/cache"}
    assert schema_errors("config", ok) == []


def test_rule_nesting_limited_to_scope_and_match():
    bad = {"id": "x", "extra": {"a": 1}}
    assert schema_errors("rule", bad)[0].field == "extra"
    deep = {"id": "x", "scope": {"providers": [], "nested": {"a": 1}}}
    assert schema_errors("rule", deep)[0].field == "scope.nested"


def test_partial_rows_validate_and_null_is_allowed_after_strip():
    assert schema_errors("rule", strip_nulls({"id": "x", "notes": None, "scope": {"k8s_min": None}})) == []
    assert schema_errors("rule", strip_nulls(json.loads('{"id":"x","enabled":false}'))) == []


def test_probe_rejects_unknown_fetch_action():
    row = {"id": "p", "fetch": [{"as": "a", "action": "exec"}]}
    e = schema_errors("probe", row)[0]
    assert e.field == "fetch[0].action" and e.message == "must be one of get, list, events, logs"


def test_secrets_schema_accepts_references_only():
    assert schema_errors("secrets", {"token": "env:KORB_TOKEN", "k": "file:/run/secrets/k"}) == []
    e = schema_errors("secrets", {"token": "plain-value"})[0]
    assert e.field == "token" and "plain-value" not in e.message
