import pytest

from korb.errors import ValidationError
from korb.loader import jsonl_files, load_jsonl


def test_rows_track_file_and_line_and_skip_blank(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_text('{"id":"a"}\n\n   \n{"id":"b"}\n')
    rows, _ = load_jsonl(p)
    assert [(r.data["id"], r.line, r.file) for r in rows] == [("a", 1, p), ("b", 4, p)]


def test_malformed_line_reports_line(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_text('{"id":"a"}\n{"id": }\n')
    with pytest.raises(ValidationError) as ei:
        load_jsonl(p)
    assert (ei.value.file, ei.value.line, ei.value.field) == (p, 2, "$")


def test_only_jsonl_files_listed(tmp_path):
    (tmp_path / "a.jsonl").write_text("")
    (tmp_path / "b.txt").write_text("")
    (tmp_path / "sub.jsonl").mkdir()
    assert jsonl_files(tmp_path) == [tmp_path / "a.jsonl"]
