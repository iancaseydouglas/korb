import json

import pytest

from korb.fetch import (ACTIONS, BackendError, FakeBackend, make_backend, match_labels, redact,
                        run_fetch, split_resource)

DATA = {
    "server_version": "v1.30.1",
    "objects": {
        "v1/Pod": [
            {"metadata": {"name": "a", "namespace": "n1", "labels": {"app": "x", "t": "1"}}, "status": {"phase": "Running"}},
            {"metadata": {"name": "b", "namespace": "n2", "labels": {"app": "y"}}, "status": {"phase": "Pending"}},
        ],
        "v1/Secret": [{"kind": "Secret", "metadata": {"name": "s", "namespace": "n1"}, "data": {"pw": "c2VjcmV0"}}],
        "v1/Event": [
            {"metadata": {"namespace": "n1"}, "involvedObject": {"name": "a"}, "reason": "R1", "message": "m1"},
            {"metadata": {"namespace": "n1"}, "involvedObject": {"name": "z"}, "reason": "R2", "message": "m2"},
        ],
    },
    "logs": {"n1/a/c": "l1\nl2\nl3"},
}


@pytest.fixture
def fake():
    return FakeBackend(DATA)


def test_list_filters(fake):
    assert len(fake.list("v1/Pod")) == 2
    assert [p["metadata"]["name"] for p in fake.list("v1/Pod", "n1")] == ["a"]
    assert [p["metadata"]["name"] for p in fake.list("v1/Pod", label_selector="app=y")] == ["b"]
    assert [p["metadata"]["name"] for p in fake.list("v1/Pod", field_selector="status.phase=Pending")] == ["b"]
    assert fake.list("v1/Pod", "n1", label_selector="app=y") == []


def test_label_selector_operators():
    labels = {"a": "1"}
    assert match_labels(labels, "a") and match_labels(labels, "a!=2") and match_labels(labels, "!b")
    assert not match_labels(labels, "a=2") and not match_labels(labels, "b")


def test_get_and_missing_get_yields_empty(fake):
    assert fake.get("v1/Pod", "n1", "a")["status"]["phase"] == "Running"
    assert run_fetch(fake, {"action": "get", "resource": "v1/Pod", "namespace": "n1", "name": "nope"}) == {}


def test_events_logs(fake):
    assert [e["reason"] for e in run_fetch(fake, {"action": "events", "namespace": "n1", "name": "a"})] == ["R1"]
    assert len(run_fetch(fake, {"action": "events", "namespace": "n1"})) == 2
    assert run_fetch(fake, {"action": "logs", "namespace": "n1", "name": "a", "container": "c", "tail_lines": 2}) == ["l2", "l3"]
    assert run_fetch(fake, {"action": "logs", "namespace": "n1", "name": "a"}) == ["l1", "l2", "l3"]


def test_secret_values_never_returned(fake):
    out = json.dumps(fake.list("v1/Secret"))
    assert "c2VjcmV0" not in out and "pw" in out


def test_redact_env_and_noise():
    pod = {"metadata": {"managedFields": [1], "annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{x}", "keep": "1"}},
           "spec": {"containers": [{"env": [{"name": "DB_PASSWORD", "value": "hunter2"}, {"name": "MODE", "value": "fast"}]}]}}
    out = redact(pod)
    assert "managedFields" not in out["metadata"]
    assert out["metadata"]["annotations"] == {"keep": "1"}
    env = out["spec"]["containers"][0]["env"]
    assert env[0]["value"] != "hunter2" and env[1]["value"] == "fast"


def test_resolve_kind_and_supports(fake):
    assert fake.resolve_kind("Pod") == "v1/Pod" and fake.resolve_kind("Nope") == ""
    assert fake.supports("v1/Pod") and not fake.supports("v1/Nope")
    assert fake.server_version() == "v1.30.1"


def test_registry_and_errors(fake):
    assert {"get", "list", "events", "logs"} <= set(ACTIONS)
    with pytest.raises(BackendError, match="unknown fetch action"):
        run_fetch(fake, {"action": "exec"})
    with pytest.raises(BackendError, match="requires 'resource'"):
        run_fetch(fake, {"action": "list"})
    with pytest.raises(BackendError):
        split_resource("Pod")
    with pytest.raises(BackendError, match="unknown backend"):
        make_backend("nope")


def test_fake_from_file(tmp_path):
    p = tmp_path / "f.json"
    p.write_text(json.dumps(DATA))
    assert make_backend("fake", fixture=str(p)).server_version() == "v1.30.1"
    with pytest.raises(BackendError):
        FakeBackend.from_file(tmp_path / "missing.json")
