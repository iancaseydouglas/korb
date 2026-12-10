"""The quickstart flow against recording stubs: order of calls, opt-in scenarios, gate failures."""
import json
import os
import re
import shutil
import signal
import subprocess
import time

import pytest

from conftest import ROOT
from sandbox import Sandbox

ALL = ["01-image-pull", "02-missing-configmap", "03-unschedulable", "04-no-endpoints", "05-oomkilled"]


def gate_diag(sb, start=0):
    """Index of the first whole-cluster `korb diagnose` that returned zero findings."""
    for i, line in enumerate(sb.calls()[start:], start):
        if line.startswith("korb diagnose") and "--namespace" not in line and "[findings=0]" in line:
            return i
    return -1


def table_row(out, name):
    m = re.search(rf"^{re.escape(name)}\s+(.+?)\s{{2,}}(\S+)\s*$", out, re.M)
    assert m, f"no row for {name} in:\n{out}"
    return m.group(1).strip(), m.group(2)


# ------------------------------------------------------------------------------ default run

@pytest.mark.parametrize("cni", ["kindnet", "cilium"])
def test_default_run_stops_after_the_gate_and_applies_no_break_yaml(tmp_path, cni):
    sb = Sandbox(tmp_path)
    r = sb.run("all", "--cni", cni)
    assert r.returncode == 0, r.stderr
    assert sb.break_applies() == []
    assert not any("delete namespace" in c for c in sb.calls())
    assert "HEALTH GATE PASSED" in r.stderr
    assert table_row(r.stdout, "HEALTH GATE")[0] == "PASS"
    for name in ALL:
        assert table_row(r.stdout, name) == ("NOT SELECTED", "-")
    assert f"CNI: {cni}" in r.stdout
    assert "Failure scenarios were not run (none selected)" in r.stdout
    assert "make quickstart SCENARIOS=all" in r.stdout and "--scenarios all" in r.stdout
    assert "OVERALL: PASS" in r.stdout
    assert gate_diag(sb) > sb.find("apply -f")


def test_plain_make_quickstart_matches_the_script_default(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.make("quickstart")
    assert r.returncode == 0, r.stderr
    assert sb.break_applies() == [] and "OVERALL: PASS" in r.stdout
    assert "Failure scenarios were not run" in r.stdout


@pytest.mark.parametrize("value", ["", "0"])
def test_empty_or_zero_selection_means_none(tmp_path, value):
    sb = Sandbox(tmp_path)
    r = sb.run("all", KORB_SCENARIOS=value)
    assert r.returncode == 0 and sb.break_applies() == []
    sb2 = Sandbox(tmp_path / "m")
    r2 = sb2.make("quickstart", f"SCENARIOS={value}")
    assert r2.returncode == 0 and sb2.break_applies() == []
    assert r2.stdout.count("NOT SELECTED") == 5


def test_healthy_target_stops_at_a_healthy_cluster(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.make("healthy", "SCENARIOS=all")      # even with SCENARIOS set, healthy never breaks anything
    assert r.returncode == 0, r.stderr
    assert sb.break_applies() == []
    assert "make break N=3" in r.stdout and "make revert N=3" in r.stdout


# ------------------------------------------------------------------------------ opt-in forms

CASES = [
    (["--scenarios"], ALL),
    (["--scenarios", "all"], ALL),
    (["--scenarios=all"], ALL),
    (["--with-failures"], ALL),
    (["--scenarios", "1,4,5"], [ALL[0], ALL[3], ALL[4]]),
    (["--scenarios=5,1,4"], [ALL[0], ALL[3], ALL[4]]),
    (["--scenarios", "3,3,2,3"], [ALL[1], ALL[2]]),
    (["--scenarios", "1"], [ALL[0]]),
    (["--scenarios=05"], [ALL[4]]),
    (["--scenarios", " 4 , 2 "], [ALL[1], ALL[3]]),
]


@pytest.mark.parametrize("flags,expected", CASES)
def test_script_flags_run_the_right_scenarios_in_numeric_order_after_the_gate(tmp_path, flags, expected):
    sb = Sandbox(tmp_path)
    r = sb.run("all", *flags)
    assert r.returncode == 0, r.stderr
    assert sb.applied_scenarios() == expected
    assert gate_diag(sb) < sb.break_applies()[0]
    for name in ALL:
        want = ("PASS", "PASS") if name in expected else ("NOT SELECTED", "-")
        assert table_row(r.stdout, name) == want
    assert "OVERALL: PASS" in r.stdout and "Failure scenarios were not run" not in r.stdout


def test_env_variable_selects_scenarios_and_flag_overrides_it(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.run("all", KORB_SCENARIOS="3,2").returncode == 0
    assert sb.applied_scenarios() == [ALL[1], ALL[2]]
    sb2 = Sandbox(tmp_path / "x")
    assert sb2.run("all", "--scenarios", "5", KORB_SCENARIOS="1,2").returncode == 0
    assert sb2.applied_scenarios() == [ALL[4]]


MAKE_CASES = [
    (["quickstart", "SCENARIOS=all"], ALL),
    (["quickstart", "SCENARIOS=1"], [ALL[0]]),
    (["quickstart", "SCENARIOS=1,3,5"], [ALL[0], ALL[2], ALL[4]]),
    (["quickstart", "SCENARIOS=5,3"], [ALL[2], ALL[4]]),
    (["scenarios"], ALL),
    (["scenarios", "SCENARIOS=2,4"], [ALL[1], ALL[3]]),
    (["scenarios", "SCENARIOS=0"], ALL),            # `make scenarios` is itself the opt-in
]


@pytest.mark.parametrize("args,expected", MAKE_CASES)
def test_make_forms_run_the_right_scenarios(tmp_path, args, expected):
    sb = Sandbox(tmp_path)
    if args[0] == "scenarios":
        assert sb.run("up").returncode == 0      # `make scenarios` expects an existing cluster
    r = sb.make(*args)
    assert r.returncode == 0, r.stderr
    assert sb.applied_scenarios() == expected
    assert gate_diag(sb) < sb.break_applies()[0]
    assert "OVERALL: PASS" in r.stdout


def test_make_scenarios_without_a_gate_pass_in_the_same_run_still_gates_first(tmp_path):
    sb = Sandbox(tmp_path, force_findings=[{"rule": "x", "severity": "low",
                                            "target": {"kind": "Pod", "namespace": "a", "name": "b"}, "fix": "f"}])
    r = sb.make("scenarios")
    assert r.returncode != 0 and sb.break_applies() == []
    assert "HEALTH GATE FAILED" in r.stderr


def test_run_scenarios_refuses_without_a_recorded_gate_pass(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("run-scenarios", "--scenarios", "all")
    assert r.returncode == 1 and "refusing to apply any break.yaml" in r.stderr
    assert sb.break_applies() == []


# ------------------------------------------------------------------------------ invalid input

BAD = [
    (["--scenarios", "9"], 2, "scenario 9 does not exist"),
    (["--scenarios", "1,x"], 2, "invalid scenario 'x'"),
    (["--scenarios", "0,1"], 2, "scenario 0 does not exist"),
    (["--scenarios", "1,,3"], 2, "invalid scenario ''"),
    (["--scenarios", "1,3,"], 2, "trailing comma"),
    (["--scenarios", "6"], 2, "does not exist"),
    (["--scenarios=-1"], 2, "invalid scenario '-1'"),
    (["--scenarios="], 64, "needs a value"),
    (["--bogus"], 64, "unknown option: --bogus"),
    (["-x"], 64, "unknown option: -x"),
    (["--with-failures=yes"], 64, "unknown option"),
    (["--cni"], 64, "--cni needs a value"),
]


@pytest.mark.parametrize("flags,code,message", BAD)
def test_invalid_options_fail_before_any_cluster_work(tmp_path, flags, code, message):
    sb = Sandbox(tmp_path)
    r = sb.run("all", *flags)
    assert r.returncode == code, r.stderr
    assert message in r.stderr
    assert "usage:" in r.stderr
    assert sb.calls() == []


def test_bad_env_selection_fails_before_any_cluster_work(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("all", KORB_SCENARIOS="42")
    assert r.returncode == 2 and "scenario 42 does not exist" in r.stderr and sb.calls() == []
    sb2 = Sandbox(tmp_path / "m")
    r2 = sb2.make("quickstart", "SCENARIOS=42")
    assert r2.returncode != 0 and "scenario 42 does not exist" in r2.stderr and sb2.calls() == []


def test_scenario_flags_on_other_commands_are_a_usage_error(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("up", "--with-failures")
    assert r.returncode == 64 and "only apply to" in r.stderr and sb.calls() == []


def test_unknown_command_usage_lists_the_options(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("bogus")
    assert r.returncode == 64
    for needle in ("--scenarios", "--with-failures", "--cni", "break <n>", "revert <n>", "healthy"):
        assert needle in r.stderr


# ------------------------------------------------------------------------------ flow order

@pytest.mark.parametrize("cni", ["kindnet", "cilium"])
def test_full_flow_order_for_every_scenario(tmp_path, cni):
    sb = Sandbox(tmp_path)
    r = sb.run("all", "--cni", cni, "--scenarios", "all")
    assert r.returncode == 0, r.stderr
    calls = sb.calls()
    first_break = sb.break_applies()[0]

    # cluster up, then every health step, then a zero-finding diagnose, all before the first break
    up_done = sb.find("wait --for=condition=Ready nodes")
    nodes = sb.find("get nodes -o json", up_done)
    pods = sb.find("-n kube-system get pods -o json", up_done)
    baseline = sb.find("apply -f " + str(sb.root / "poc/baseline/baseline.yaml"))
    rollout = sb.find("-n korb-baseline rollout status deployment/baseline-web")
    diag = gate_diag(sb)
    assert 0 <= up_done < nodes < pods < baseline < rollout < diag < first_break
    if cni == "cilium":
        assert sb.find("cilium install") < sb.find("cilium hubble enable") < up_done

    # each scenario: apply -> verify -> revert -> full health re-check, before the next apply
    applies = sb.break_applies()
    assert len(applies) == 5
    for n, a in enumerate(applies):
        end = applies[n + 1] if n + 1 < len(applies) else len(calls)
        window = calls[a:end]
        ns = json.loads((sb.root / "poc/scenarios" / ALL[n] / "expected.json").read_text())["namespace"]
        verify = next(i for i, c in enumerate(window) if f"--namespace {ns}" in c)
        revert = next(i for i, c in enumerate(window) if f"delete namespace {ns}" in c)
        nodes_i = next(i for i, c in enumerate(window) if "get nodes -o json" in c)
        pods_i = next(i for i, c in enumerate(window) if "-n kube-system get pods" in c)
        roll_i = next(i for i, c in enumerate(window) if "rollout status deployment/baseline-web" in c)
        diag_i = next(i for i, c in enumerate(window) if c.startswith("korb diagnose") and "--namespace" not in c)
        assert 0 < verify < revert < nodes_i < pods_i < roll_i < diag_i
        assert "[findings=0]" in window[diag_i]
        assert sb.break_applies().count(a) == 1
    # every selected scenario is applied after the gate, in order
    assert sb.applied_scenarios() == ALL
    assert "OVERALL: PASS" in r.stdout
    for name in ALL:
        assert table_row(r.stdout, name) == ("PASS", "PASS")
    assert sb.state()["broken"] == {}


def test_revert_happens_even_when_korb_never_finds_the_scenario(tmp_path):
    sb = Sandbox(tmp_path, no_scenario_findings=True)
    r = sb.run("all", "--scenarios", "1,2")
    assert r.returncode == 1
    assert "verify failed" in r.stderr
    assert table_row(r.stdout, ALL[0]) == ("FAIL", "PASS")       # reverted and healthy, but not diagnosed
    assert table_row(r.stdout, ALL[1]) == ("FAIL", "PASS")
    assert sb.applied_scenarios() == ALL[:2]
    assert sb.state()["broken"] == {}
    assert "OVERALL: FAIL" in r.stdout


def test_failed_apply_still_reverts_and_the_run_continues(tmp_path):
    sb = Sandbox(tmp_path, apply_break_fails=True)
    r = sb.run("all", "--scenarios", "1,2")
    assert r.returncode == 1
    assert sb.applied_scenarios() == ALL[:2]
    assert sb.state()["broken"] == {}
    first = sb.break_applies()[0]
    assert sb.find("delete namespace korb-s01-image-pull", first) > first
    assert table_row(r.stdout, ALL[0]) == ("FAIL", "PASS")


def test_sigterm_during_a_scenario_still_reverts_it(tmp_path):
    sb = Sandbox(tmp_path, hang_diagnose_in_scenario=True)
    proc = subprocess.Popen([str(sb.root / "poc/quickstart.sh"), "all", "--scenarios", "3"],
                            env=sb.env(VERIFY_TIMEOUT="60"), cwd=sb.root, start_new_session=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 30
        while time.time() < deadline and sb.find("--namespace korb-s03-unschedulable") < 0:
            time.sleep(0.05)
        assert sb.find("--namespace korb-s03-unschedulable") >= 0, "scenario never reached the verify step"
        os.killpg(proc.pid, signal.SIGTERM)
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
    assert proc.returncode == 143, err
    assert "reverting scenario 3 before exiting" in err
    applied = sb.break_applies()[0]
    assert sb.find("delete namespace korb-s03-unschedulable", applied) > applied
    assert sb.state()["broken"] == {}


# ------------------------------------------------------------------------------ gate failures

FINDING = {"rule": "image-pull-not-found", "severity": "low",
           "target": {"kind": "Pod", "namespace": "oops", "name": "web-1"}, "fix": "Fix the tag."}

GATE_FAILURES = [
    ({"force_findings": [FINDING]}, ["step d", "rule=image-pull-not-found", "severity=low", "target=Pod oops/web-1",
                                      "fix=Fix the tag."]),
    ({"nodes_not_ready": ["korb-poc-worker"]}, ["step b", "node korb-poc-worker: not Ready"]),
    ({"kube_system": "crashloop"}, ["step b", "broken-addon-1", "CrashLoopBackOff"]),
    ({"baseline_ready": False}, ["step c", "baseline-web"]),
    ({"diagnose_fail": True}, ["step d", "korb diagnose failed", "cannot reach the cluster"]),
    ({"diagnose_invalid_json": True}, ["step d", "malformed JSON"]),
    ({"diagnose_errors": ["some-rule: cannot list Pod: boom"]}, ["step d", "cannot list Pod"]),
]


@pytest.mark.parametrize("knobs,needles", GATE_FAILURES, ids=lambda v: v if isinstance(v, str) else None)
@pytest.mark.parametrize("with_scenarios", [False, True])
def test_failing_gate_means_no_break_yaml_and_a_loud_failure(tmp_path, knobs, needles, with_scenarios):
    sb = Sandbox(tmp_path, **knobs)
    args = ["all", "--scenarios", "all"] if with_scenarios else ["all"]
    r = sb.run(*args)
    assert r.returncode != 0
    assert sb.break_applies() == []
    assert not any("delete namespace" in c for c in sb.calls())
    assert "HEALTH GATE FAILED" in r.stderr
    for n in needles:
        assert n in r.stderr, (n, r.stderr)
    assert "what to do:" in r.stderr
    assert table_row(r.stdout, "HEALTH GATE")[0] == "FAIL"
    expected = "NOT RUN" if with_scenarios else "NOT SELECTED"
    for name in ALL:
        assert table_row(r.stdout, name)[0] == expected
    assert "OVERALL: FAIL" in r.stdout


def test_gate_fails_loudly_when_the_cluster_is_missing(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("health")
    assert r.returncode == 1 and "HEALTH GATE FAILED at step a" in r.stderr and "make healthy" in r.stderr


def test_a_gate_failure_on_make_also_prints_the_summary(tmp_path):
    sb = Sandbox(tmp_path, force_findings=[FINDING])
    r = sb.make("quickstart", "SCENARIOS=all")
    assert r.returncode != 0 and sb.break_applies() == []
    assert "HEALTH GATE FAILED" in r.stderr
    assert table_row(r.stdout, "HEALTH GATE")[0] == "FAIL" and "OVERALL: FAIL" in r.stdout
    assert table_row(r.stdout, ALL[0])[0] == "NOT RUN"


def test_failing_recheck_stops_the_run_with_not_run_rows(tmp_path):
    sb = Sandbox(tmp_path, unhealthy_after_revert=["korb-s02-missing-configmap"])
    r = sb.run("all", "--scenarios", "all")
    assert r.returncode == 1
    assert sb.applied_scenarios() == ALL[:2]
    assert table_row(r.stdout, ALL[0]) == ("PASS", "PASS")
    assert table_row(r.stdout, ALL[1]) == ("PASS", "FAIL")
    for name in ALL[2:]:
        assert table_row(r.stdout, name) == ("NOT RUN", "-")
    assert "HEALTH RE-CHECK FAILED" in r.stderr and "leftover-finding" in r.stderr
    assert "remaining scenarios are NOT RUN" in r.stderr
    assert "OVERALL: FAIL" in r.stdout


def test_not_selected_scenarios_are_not_reported_as_not_run_after_a_recheck_failure(tmp_path):
    sb = Sandbox(tmp_path, unhealthy_after_revert=["korb-s02-missing-configmap"])
    r = sb.run("all", "--scenarios", "2,4")
    assert r.returncode == 1
    assert table_row(r.stdout, ALL[1]) == ("PASS", "FAIL")
    assert table_row(r.stdout, ALL[3]) == ("NOT RUN", "-")
    for name in (ALL[0], ALL[2], ALL[4]):
        assert table_row(r.stdout, name) == ("NOT SELECTED", "-")


# ------------------------------------------------------------------------------ break / revert / scenario

def test_break_gates_first_then_leaves_the_scenario_applied(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.run("up").returncode == 0
    r = sb.run("break", "3")
    assert r.returncode == 0, r.stderr
    assert gate_diag(sb) < sb.break_applies()[0]
    assert sb.applied_scenarios() == [ALL[2]]
    assert "unschedulable-insufficient-resources" in r.stderr         # the diagnosis is shown
    assert sb.state()["broken"].keys() == {"korb-s03-unschedulable"}   # left broken
    assert "make revert N=3" in r.stderr
    assert not any(c.endswith("--wait=true") and "korb-s03" in c for c in sb.calls()[sb.break_applies()[0]:])


def test_break_refuses_on_an_unhealthy_cluster(tmp_path):
    sb = Sandbox(tmp_path, force_findings=[FINDING])
    assert sb.run("up").returncode == 0
    r = sb.run("break", "3")
    assert r.returncode != 0 and sb.break_applies() == []
    assert "HEALTH GATE FAILED" in r.stderr and "refusing to break scenario 3" in r.stderr


def test_make_break_on_an_unhealthy_cluster_refuses(tmp_path):
    sb = Sandbox(tmp_path, clusters=["korb-poc"], cni="kindnet", nodes_not_ready=["korb-poc-worker"])
    r = sb.make("break", "N=3")
    assert r.returncode != 0 and sb.break_applies() == []
    assert "refusing to break scenario 3" in r.stderr


def test_make_break_and_revert_roundtrip(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.make("healthy").returncode == 0
    assert sb.make("break", "N=4").returncode == 0
    assert list(sb.state()["broken"]) == ["korb-s04-no-endpoints"]
    r = sb.make("revert", "N=4")
    assert r.returncode == 0, r.stderr
    assert sb.state()["broken"] == {}
    revert = sb.find("delete namespace korb-s04-no-endpoints", sb.break_applies()[0])
    assert revert > 0 and gate_diag(sb, revert) > revert              # health re-check after the revert
    assert "cluster healthy again" in r.stderr


def test_revert_reports_a_failed_recheck(tmp_path):
    sb = Sandbox(tmp_path, unhealthy_after_revert=["korb-s04-no-endpoints"])
    sb.run("up")
    assert sb.run("break", "4").returncode == 0
    r = sb.run("revert", "4")
    assert r.returncode == 1 and "HEALTH RE-CHECK FAILED" in r.stderr


@pytest.mark.parametrize("cmd", ["break", "revert", "scenario"])
def test_scenario_commands_validate_the_number(tmp_path, cmd):
    sb = Sandbox(tmp_path)
    assert sb.run(cmd).returncode == 2
    assert sb.run(cmd, "x").returncode == 2
    r = sb.run(cmd, "99")
    assert r.returncode == 2 and "scenario 99 does not exist" in r.stderr
    assert sb.break_applies() == []


def test_single_scenario_has_the_gate_before_and_after(tmp_path):
    sb = Sandbox(tmp_path)
    sb.run("up")
    r = sb.run("scenario", "4")
    assert r.returncode == 0, r.stderr
    b = sb.break_applies()[0]
    before = gate_diag(sb)
    after = gate_diag(sb, b)
    revert = sb.find("delete namespace korb-s04-no-endpoints", b)
    assert 0 <= before < b < revert < after
    assert "scenario 4: PASS" in r.stderr
    assert table_row(r.stdout, ALL[3]) == ("PASS", "PASS")
    assert table_row(r.stdout, ALL[0]) == ("NOT SELECTED", "-")


def test_single_scenario_does_not_break_an_unhealthy_cluster(tmp_path):
    sb = Sandbox(tmp_path, force_findings=[FINDING])
    sb.run("up")
    r = sb.run("scenario", "4")
    assert r.returncode == 1 and sb.break_applies() == [] and "scenario 4: FAIL" in r.stderr


# ------------------------------------------------------------------------------ idempotence, cilium target

def test_rerunning_healthy_on_an_existing_cluster_works(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.make("healthy").returncode == 0
    r = sb.make("healthy")
    assert r.returncode == 0, r.stderr
    assert len(sb.indices("kind create")) == 1
    baseline = [c for c in sb.calls() if c.endswith("poc/baseline/baseline.yaml")]
    assert len(baseline) == 2 and all(" apply -f " in c for c in baseline)       # apply, never create
    assert not any(" create " in c and c.startswith("kubectl") for c in sb.calls())
    assert sb.state()["baseline_applied"] is True


def test_make_cilium_is_a_healthy_cluster_on_cilium_without_breakage(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.make("cilium", "SCENARIOS=all")
    assert r.returncode == 0, r.stderr
    assert sb.state()["cni"] == "cilium" and sb.state()["hubble"] is True
    assert sb.break_applies() == []
    assert "CNI: cilium" in r.stdout
    assert sb.find("cilium hubble enable") < gate_diag(sb)


def test_make_cilium_ignores_a_conflicting_cni_override(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.make("cilium", "CNI=kindnet").returncode == 0
    assert sb.state()["cni"] == "cilium"


def test_make_up_is_cluster_only(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.make("up").returncode == 0
    assert not any(c.startswith("korb diagnose") for c in sb.calls())
    assert not any("baseline" in c for c in sb.calls())


def test_make_health_reapplies_only_the_baseline(tmp_path):
    sb = Sandbox(tmp_path)
    sb.make("up")
    r = sb.make("health")
    assert r.returncode == 0, r.stderr
    applies = [c for c in sb.calls() if " apply " in c]
    assert len(applies) == 1 and applies[0].endswith("baseline.yaml")
    assert len(sb.indices("kind create")) == 1


# ------------------------------------------------------------------------------ scenario discovery

def test_list_scenarios_is_derived_from_the_directories_in_numeric_order(tmp_path):
    sb = Sandbox(tmp_path)
    assert sb.run("list-scenarios").stdout.split() == ALL
    scen = sb.root / "poc" / "scenarios"
    for name in ("10-bar", "06-foo", "7-seven", "100-big"):
        shutil.copytree(scen / ALL[0], scen / name)
    (scen / "notes").mkdir()
    (scen / "README.txt").write_text("not a scenario")
    r = sb.run("list-scenarios")
    assert r.returncode == 0
    assert r.stdout.split() == ALL + ["06-foo", "7-seven", "10-bar", "100-big"]


def test_new_scenario_dirs_are_selectable_and_run_in_numeric_order(tmp_path):
    sb = Sandbox(tmp_path)
    scen = sb.root / "poc" / "scenarios"
    for name in ("10-bar", "06-foo"):
        shutil.copytree(scen / ALL[1], scen / name)
        exp = json.loads((scen / name / "expected.json").read_text())
        exp.update(scenario=name, namespace=f"korb-s{name[:2]}-x")
        (scen / name / "expected.json").write_text(json.dumps(exp))
        (scen / name / "break.yaml").write_text(
            (scen / name / "break.yaml").read_text().replace("korb-s02-missing-configmap", exp["namespace"]))
    r = sb.run("all", "--scenarios", "10,2,6")
    assert r.returncode == 0, r.stderr
    assert sb.applied_scenarios() == [ALL[1], "06-foo", "10-bar"]
    r2 = Sandbox(tmp_path / "all").run("all", "--scenarios", "all")
    assert r2.returncode == 0
    sb3 = Sandbox(tmp_path / "t3")
    shutil.copytree(sb3.root / "poc/scenarios" / ALL[1], sb3.root / "poc/scenarios/10-bar")
    r3 = sb3.run("all", "--with-failures")
    assert r3.returncode == 0
    assert sb3.applied_scenarios() == ALL + ["10-bar"]
    assert table_row(r3.stdout, "10-bar") == ("PASS", "PASS")


def test_two_before_ten_even_when_names_are_not_zero_padded(tmp_path):
    sb = Sandbox(tmp_path)
    scen = sb.root / "poc" / "scenarios"
    shutil.rmtree(scen / ALL[1])
    shutil.copytree(scen / ALL[0], scen / "2-two")
    shutil.copytree(scen / ALL[0], scen / "10-ten")
    assert sb.run("list-scenarios").stdout.split() == [ALL[0], "2-two", ALL[2], ALL[3], ALL[4], "10-ten"]
