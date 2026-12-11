"""The fleet layer (Flux, Cluster API, Cilium BGP) validates and finds faults in a management cluster."""
import json

from korb.diagnose import diagnose
from korb.fetch import FakeBackend
from korb.validate import validate

from conftest import EXAMPLES

KS = "kustomize.toolkit.fluxcd.io/v1/Kustomization"
CLUSTER = "cluster.x-k8s.io/v1beta2/Cluster"
MACHINE = "cluster.x-k8s.io/v1beta2/Machine"
BGP = "cilium.io/v2/CiliumBGPNodeConfig"


def loaded(tmp_path):
    (tmp_path / "korb.json").write_text(json.dumps({
        "schema_version": "1", "cache_dir": str(tmp_path / "cache"),
        "layers": [str(EXAMPLES / "layers/builtin"), str(EXAMPLES / "layers/fleet")]}))
    return validate(tmp_path / "korb.json", use_cache=False)


def obj(name, status, spec=None, namespace="fleet"):
    return {"metadata": {"name": name, "namespace": namespace}, "spec": spec or {}, "status": status}


def ready(status, reason="ReconciliationSucceeded"):
    return {"conditions": [{"type": "Ready", "status": status, "reason": reason}]}


def run(tmp_path, objects):
    r = loaded(tmp_path)
    res = diagnose(FakeBackend({"server_version": "v1.36.4", "objects": objects}), r.rules, r.probes)
    assert res.errors == []
    return {(f.rule_id, f.target["name"]) for f in res.findings}


def test_fleet_layer_validates_on_top_of_builtin(tmp_path):
    r = loaded(tmp_path)
    assert {l.name: l.priority for l in r.layers} == {"builtin": 0, "fleet": 100}
    assert len(r.rules) == 14 and len(r.probes) == 19


def test_management_cluster_faults(tmp_path):
    found = run(tmp_path, {
        KS: [obj("ok", ready("True")),
             obj("broken", ready("False", "HealthCheckFailed")),
             obj("follower", ready("False", "DependencyNotReady")),
             obj("parked", ready("False", "BuildFailed"), {"suspend": True})],
        CLUSTER: [obj("up", {"conditions": [{"type": "ControlPlaneInitialized", "status": "True"}]}),
                  obj("booting", {"conditions": [{"type": "ControlPlaneInitialized", "status": "False"}]}),
                  obj("new", {})],
        MACHINE: [obj("m-ok", {"phase": "Running"}), obj("m-slow", {"phase": "Provisioning"})],
    })
    assert found == {("flux-kustomization-failed", "broken"), ("flux-kustomization-waiting", "follower"),
                     ("capi-control-plane-not-initialized", "booting"), ("capi-control-plane-not-initialized", "new"),
                     ("capi-machine-not-running", "m-slow")}


def test_workload_cluster_faults(tmp_path):
    peers = lambda state: {"bgpInstances": [{"name": "klu", "peers": [{"name": "frr", "peeringState": state}]}]}
    found = run(tmp_path, {
        "v1/Node": [obj("n1", ready("True"), namespace=None), obj("n2", ready("False", "KubeletNotReady"), namespace=None)],
        BGP: [obj("n1", peers("established"), namespace=None), obj("n2", peers("active"), namespace=None)],
        "apps/v1/DaemonSet": [obj("cilium", {"desiredNumberScheduled": 2, "numberReady": 1}, namespace="kube-system"),
                              obj("idle", {"desiredNumberScheduled": 0, "numberReady": 0}, namespace="kube-system")],
    })
    assert found == {("node-not-ready", "n2"), ("cilium-bgp-peer-down", "n2"), ("daemonset-not-fully-ready", "cilium")}


def test_fleet_rules_stay_silent_without_their_crds(tmp_path):
    assert run(tmp_path, {"v1/Node": [obj("n1", ready("True"), namespace=None)]}) == set()
