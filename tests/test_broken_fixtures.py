"""Each broken fixture must fail with the exact file, line and field."""
import pytest

from korb.errors import ValidationError
from korb.validate import validate


def fail(root, name="korb.json"):
    with pytest.raises(ValidationError) as ei:
        validate(root / name, use_cache=False)
    return ei.value


def test_bad_severity(broken):
    root = broken("bad_severity")
    e = fail(root)
    assert e.file == root / "layer/rules.d/net.jsonl"
    assert (e.line, e.field) == (3, "severity")
    assert e.message == "must be one of low, medium, high, critical"
    assert e.format().endswith("net.jsonl:3: severity: must be one of low, medium, high, critical")


def test_duplicate_id(broken):
    root = broken("duplicate_id")
    e = fail(root)
    assert e.file == root / "layer/rules.d/b.jsonl"
    assert (e.line, e.field) == (2, "id")
    assert "duplicate id 'r1'" in e.message and "a.jsonl:1" in e.message


def test_unknown_probe_in_match(broken):
    root = broken("unknown_probe")
    e = fail(root)
    assert e.file == root / "layer/rules.d/a.jsonl"
    assert (e.line, e.field) == (2, "match.probe")
    assert e.message == "unknown probe 'ghost'"


def test_unknown_probe_in_confirm(broken):
    root = broken("unknown_confirm")
    e = fail(root)
    assert e.file == root / "layer/rules.d/a.jsonl"
    assert (e.line, e.field) == (1, "confirm[1]")
    assert e.message == "unknown probe 'ghost'"


def test_bad_cel(broken):
    root = broken("bad_cel")
    e = fail(root)
    assert e.file == root / "layer/probes.d/p.jsonl"
    assert (e.line, e.field) == (2, "expr")
    assert e.message.startswith("CEL syntax error")


def test_priority_conflict(broken):
    root = broken("priority_conflict")
    e = fail(root)
    assert e.file == root / "layer_b/rules.d/r.jsonl"
    assert (e.line, e.field) == (2, "severity")
    assert "priority conflict" in e.message and "priority 200" in e.message


def test_malformed_json_line(broken):
    root = broken("malformed_line")
    e = fail(root)
    assert e.file == root / "layer/rules.d/a.jsonl"
    assert (e.line, e.field) == (2, "$")
    assert e.message.startswith("invalid JSON")


def test_missing_required_field_after_merge(broken):
    root = broken("missing_required")
    e = fail(root)
    assert e.file == root / "layer/rules.d/a.jsonl"
    assert (e.line, e.field) == (1, "title")
    assert "is required" in e.message


def test_stops_at_first_error(broken):
    """bad_severity has one error; the message is a single line (no error lists)."""
    e = fail(broken("bad_severity"))
    assert "\n" not in e.format()
