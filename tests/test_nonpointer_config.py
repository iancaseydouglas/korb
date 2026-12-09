"""korb.json accepts pointers only; anything else is rejected with file, line and field."""
import json

import pytest

from korb.errors import ValidationError
from korb.validate import validate
from conftest import BROKEN

PATH_MSG = "must be a plain path (no inline data, URLs, or env:/file: references)"

CASES = [
    # file, line of the offending key/value, field, message
    ("object_value.json", 6, "values", PATH_MSG),
    ("number_value.json", 6, "cache_dir", PATH_MSG),
    ("boolean_value.json", 6, "secrets", PATH_MSG),
    ("null_value.json", 6, "cache_dir", PATH_MSG),
    ("inline_json_string.json", 6, "values", PATH_MSG),
    ("secret_ref.json", 6, "secrets", PATH_MSG),
    ("inline_layer_object.json", 3, "layers[0]", PATH_MSG),
    ("extra_inline_key.json", 6, "team", "unexpected property"),
]


@pytest.mark.parametrize("name,line,field,message", CASES)
def test_nonpointer_rejected(name, line, field, message):
    path = BROKEN / "nonpointer" / name
    with pytest.raises(ValidationError) as ei:
        validate(path, use_cache=False)
    e = ei.value
    assert e.file == path
    assert (e.line, e.field, e.message) == (line, field, message)


def test_every_nonpointer_fixture_is_covered():
    on_disk = {p.name for p in (BROKEN / "nonpointer").glob("*.json")}
    assert on_disk == {c[0] for c in CASES}


def test_wrong_schema_version_and_missing_layers(tmp_path):
    p = tmp_path / "korb.json"
    p.write_text(json.dumps({"schema_version": "2", "layers": ["x"]}, indent=2))
    with pytest.raises(ValidationError) as ei:
        validate(p, use_cache=False)
    assert (ei.value.line, ei.value.field, ei.value.message) == (2, "schema_version", 'must be "1"')
    p.write_text(json.dumps({"schema_version": "1"}, indent=2))
    with pytest.raises(ValidationError) as ei:
        validate(p, use_cache=False)
    assert (ei.value.field, ei.value.message) == ("layers", "is required")


def test_malformed_korb_json_reports_line(tmp_path):
    p = tmp_path / "korb.json"
    p.write_text('{\n  "schema_version": "1",\n  "layers": [\n')
    with pytest.raises(ValidationError) as ei:
        validate(p, use_cache=False)
    assert ei.value.file == p and ei.value.line >= 3 and ei.value.field == "$"


def test_missing_layer_directory(tmp_path):
    p = tmp_path / "korb.json"
    p.write_text(json.dumps({"schema_version": "1", "layers": ["nope"]}, indent=2))
    with pytest.raises(ValidationError) as ei:
        validate(p, use_cache=False)
    e = ei.value
    assert (e.line, e.field, e.message) == (4, "layers[0]", "directory does not exist")
