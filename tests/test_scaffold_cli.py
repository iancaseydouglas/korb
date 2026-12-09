import json
import stat
import sys
import textwrap

import pytest
from typer.testing import CliRunner

from korb.cli import app
from korb.scaffold import MARKER, placeholder, required_paths

runner = CliRunner()


def cfg(examples):
    return ["--config", str(examples / "korb.json")]


def test_placeholder_has_every_schema_field_and_marks_required():
    row = placeholder("rule")
    from korb.schemas import load_schema
    assert set(row) == set(load_schema("rule")["properties"])
    assert row["id"] == MARKER and row["match"]["kind"] == MARKER and row["severity"] == "medium"
    assert set(row["scope"]) == {"providers", "k8s_min", "k8s_max", "requires"}
    assert required_paths("rule") == ["id", "title", "severity", "match.kind", "explain", "fix"]
    assert required_paths("probe") == ["id", "kind", "expr"]
    assert placeholder("config")["layers"] == ["layers/builtin"]


def test_rules_new_prompts_required_only_with_defaults(examples):
    answers = "my-rule\nMy title\n\nPod\nWhy it happens\nHow to fix\n"   # blank severity -> default medium
    r = runner.invoke(app, ["rules", "new", *cfg(examples)], input=answers)
    assert r.exit_code == 0, r.output
    # highest-priority layer is team-platform
    line = (examples / "layers/team/rules.d/local.jsonl").read_text().strip()
    row = json.loads(line)
    assert row["id"] == "my-rule" and row["severity"] == "medium" and row["match"] == {"kind": "Pod", "probe": ""}
    assert row["enabled"] is True and row["tags"] == []
    assert runner.invoke(app, ["rules", "show", "my-rule", *cfg(examples)]).exit_code == 0


def test_rules_new_layer_option(examples):
    r = runner.invoke(app, ["rules", "new", "--layer", "builtin", *cfg(examples)],
                      input="r2\nT\nhigh\nService\nE\nF\n")
    assert r.exit_code == 0, r.output
    assert (examples / "layers/builtin/rules.d/local.jsonl").exists()
    r = runner.invoke(app, ["rules", "new", "--layer", "nope", *cfg(examples)])
    assert r.exit_code == 2 and "no layer named" in r.output


def test_rules_new_rolls_back_invalid_append(examples):
    # match.probe names a probe that doesn't exist -> would fail full validation; use --edit to set it
    script = examples.parent / "ed.py"
    script.write_text(textwrap.dedent("""
        import json, sys
        p = sys.argv[1]; d = json.load(open(p))
        d.update(id="bad", title="t", explain="e", fix="f"); d["match"] = {"kind": "Pod", "probe": "ghost"}
        json.dump(d, open(p, "w"))
    """))
    r = runner.invoke(app, ["rules", "new", "--edit", *cfg(examples)],
                      env={"EDITOR": f"{sys.executable} {script}"})
    assert r.exit_code == 2 and "unknown probe 'ghost'" in r.output
    assert not (examples / "layers/team/rules.d/local.jsonl").exists()


def test_rules_new_edit_with_editor_script(examples):
    script = examples.parent / "ed.py"
    script.write_text(textwrap.dedent("""
        import json, sys
        p = sys.argv[1]
        d = json.load(open(p))
        assert d["id"] == "<REQUIRED>" and "tags" in d and "scope" in d     # full placeholder shown
        d.update(id="edited-rule", title="Edited", severity="low", explain="e", fix="f")
        d["match"]["kind"] = "Node"
        json.dump(d, open(p, "w"), indent=2)
    """))
    r = runner.invoke(app, ["rules", "new", "--edit", *cfg(examples)],
                      env={"EDITOR": f"{sys.executable} {script}"})
    assert r.exit_code == 0, r.output
    row = json.loads((examples / "layers/team/rules.d/local.jsonl").read_text())
    assert row["id"] == "edited-rule" and row["match"]["kind"] == "Node"


def test_edit_leftover_marker_rejected(examples):
    r = runner.invoke(app, ["rules", "new", "--edit", *cfg(examples)], env={"EDITOR": "true"})
    assert r.exit_code == 2 and "REQUIRED" in r.output
    assert not (examples / "layers/team/rules.d/local.jsonl").exists()


def test_edit_requires_editor(examples, monkeypatch):
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.delenv("VISUAL", raising=False)
    r = runner.invoke(app, ["rules", "new", "--edit", *cfg(examples)])
    assert r.exit_code == 2 and "EDITOR" in r.output


def test_edit_invalid_json_and_schema_error(examples):
    script = examples.parent / "bad.py"
    script.write_text("import sys; open(sys.argv[1], 'w').write('{nope')")
    r = runner.invoke(app, ["rules", "new", "--edit", *cfg(examples)], env={"EDITOR": f"{sys.executable} {script}"})
    assert r.exit_code == 2 and "invalid JSON" in r.output
    script.write_text("import sys, json; d=json.load(open(sys.argv[1])); d.update(id='x', severity='bogus', title='t', explain='e', fix='f'); d['match']['kind']='Pod'; json.dump(d, open(sys.argv[1],'w'))")
    r = runner.invoke(app, ["rules", "new", "--edit", *cfg(examples)], env={"EDITOR": f"{sys.executable} {script}"})
    assert r.exit_code == 2 and "severity: must be one of low, medium, high, critical" in r.output


def test_probes_new_prompt_and_edit(examples):
    r = runner.invoke(app, ["probes", "new", "--layer", "team-platform", *cfg(examples)],
                      input="my_probe\nNode\ntarget.metadata.name == 'x'\n")
    assert r.exit_code == 0, r.output
    row = json.loads((examples / "layers/team/probes.d/local.jsonl").read_text())
    assert row["fetch"] == [] and row["expr"] == "target.metadata.name == 'x'"
    r = runner.invoke(app, ["probes", "new", *cfg(examples)], input="p2\nNode\ntarget.a >\n")
    assert r.exit_code == 2 and "CEL syntax error" in r.output
    assert "p2" not in (examples / "layers/team/probes.d/local.jsonl").read_text()


def test_config_new_prompt_and_force(tmp_path):
    dest = tmp_path / "korb.json"
    r = runner.invoke(app, ["config", "new", "--config", str(dest)], input="layers/a, layers/b\n")
    assert r.exit_code == 0, r.output
    data = json.loads(dest.read_text())
    assert data == {"schema_version": "1", "layers": ["layers/a", "layers/b"], "values": "values",
                    "secrets": "secrets", "cache_dir": ".korb/cache"}
    assert runner.invoke(app, ["config", "new", "--config", str(dest)], input="x\n").exit_code == 2
    assert runner.invoke(app, ["config", "new", "--force", "--config", str(dest)], input="\n").exit_code == 0


def test_config_new_edit_rejects_inline_data(tmp_path):
    script = tmp_path / "ed.py"
    script.write_text("import sys, json; p=sys.argv[1]; d=json.load(open(p)); d['values']={'a': 1}; json.dump(d, open(p,'w'))")
    dest = tmp_path / "korb.json"
    r = runner.invoke(app, ["config", "new", "--edit", "--config", str(dest)], env={"EDITOR": f"{sys.executable} {script}"})
    assert r.exit_code == 2 and "values" in r.output and not dest.exists()


def test_rules_list_and_show_trace(examples):
    r = runner.invoke(app, ["rules", "list", *cfg(examples)])
    assert r.exit_code == 0 and "image-pull-not-found" in r.stdout and "critical" in r.stdout
    r = runner.invoke(app, ["rules", "show", "image-pull-not-found", *cfg(examples)])
    assert json.loads(r.stdout)["severity"] == "critical"
    r = runner.invoke(app, ["rules", "show", "image-pull-not-found", "--trace", *cfg(examples)])
    out = r.stdout
    assert r.exit_code == 0
    assert 'severity: "critical"\n      <- team-platform (' in out and "overrides.jsonl:1)" in out
    assert 'match.kind: "Pod"\n      <- builtin (' in out
    assert "builtin (" in out.split("refs:")[1] and "+ team-platform" in out      # union of both layers
    assert "notes" not in out                                                      # null-deleted field
    assert runner.invoke(app, ["rules", "show", "nope", *cfg(examples)]).exit_code == 2


def test_validation_runs_before_commands(broken):
    d = broken("bad_severity")
    for argv in (["rules", "list"], ["rules", "show", "x"], ["rules", "new"], ["probes", "new"]):
        r = runner.invoke(app, [*argv, "--config", str(d / "korb.json")])
        assert r.exit_code == 2 and "severity: must be one of" in r.output, argv
