
<h1 align="center">korb</h1>


<p align="center">
  <img src="assets/korb-logo.webp" width="384" alt="korb">
</p>

**korb looks deep into your Kubernetes cluster and sees *why* it is broken.** 


korb is a CLI that diagnoses unhealthy or failing workloads and explains the cause with evidence and a fix. It works the same on EKS, AKS, GKE, bare metal, Cluster API, and local clusters.


## How it works

korb's diagnostic knowledge lives in data files, not code:

- **Rules** describe a failure: what it looks like, how to confirm it, what it means, and how to fix it.
- **Probes** check a condition against the cluster. Each probe fetches what it needs with a fixed set of read-only actions (`get`, `list`, `events`, `logs`) and evaluates a [CEL](https://cel.dev/) expression that returns true or false.
- **Layers** group rules and probes. A team can override or extend the built-in rules without touching them.

The engine is small, written in Python 3.11+, and only loads, validates, merges, and runs that data. Every data file is plain JSON or JSON Lines, so a future engine in another language can reuse all of it unchanged.

### Design guarantees

- **Read-only.** korb never changes your cluster.
- **Secrets stay secret.** Secret files hold references (`env:NAME`, `file:/path`) that are resolved in memory and never stored, logged, cached, or printed.
- **Validated first.** Every command validates all config and data before doing anything else.

## Quick start

Bring up a healthy POC cluster, break it on purpose, and let korb find the cause:

```bash
make quickstart                              # prereqs, venv, validate, cluster, health gate; then stops
make break N=4                               # apply scenario 04 (Service selector mismatch) and leave it broken
.venv/bin/korb diagnose --config examples/korb.json    # find and explain the problem
make revert N=4                              # undo it and re-check that the cluster is healthy
make down                                    # delete the cluster
```

A plain `make quickstart` never breaks anything. It stops at a healthy cluster, and failure scenarios run only when you opt in (see [Quick start options](#quick-start-options)).

`poc/kind-bootstrap.sh` is idempotent and runs on Linux (x86_64 and aarch64). If they're missing, it installs Docker, a pinned version of kind, and kubectl, and checks the sha256 of every downloaded binary before installing it. Set `KORB_NO_INSTALL=1` to report what is missing instead of installing it. The cluster has one control-plane node and two workers, with host ports 80 and 443 mapped to the control plane.

### What the first run does

`make quickstart` runs these steps in order and stops at the first problem, with a non-zero exit and a message that names the step:

1. **prereqs**: checks curl, sudo, Python 3.11+ with venv, Docker, kind, and kubectl (and cilium-cli when `CNI=cilium`).
2. **venv**: creates `.venv` and installs korb.
3. **validate**: runs `korb validate`.
4. **up**: creates the `korb-poc` kind cluster. An existing cluster is reused.
5. **health gate**: see [Health gate](#health-gate). Nothing is broken until it passes.
6. **scenarios**: only if you opted in. Each one is applied, verified, reverted, and followed by a health re-check.
7. **summary**: prints the result table and exits 0 only if everything passed.

Expected output of a plain run:

```
== korb quick start summary ==
CNI: kindnet

STEP                           RESULT         HEALTH-AFTER
HEALTH GATE                    PASS           -
01-image-pull                  NOT SELECTED   -
02-missing-configmap           NOT SELECTED   -
03-unschedulable               NOT SELECTED   -
04-no-endpoints                NOT SELECTED   -
05-oomkilled                   NOT SELECTED   -

Failure scenarios were not run (none selected). To run them:
  make quickstart SCENARIOS=all          # or SCENARIOS=1,4,5 (SCENARIOS=1 means only scenario 1)
  poc/quickstart.sh all --scenarios all  # or --scenarios 1,4,5, or --with-failures

OVERALL: PASS
```

With `make quickstart SCENARIOS=all`, each scenario row shows `PASS PASS` (RESULT, then HEALTH-AFTER). RESULT is `FAIL` if korb did not find the expected cause. HEALTH-AFTER is `FAIL` if the cluster was not healthy again after the revert; the run then stops and the remaining scenarios show `NOT RUN`. A scenario you did not select shows `NOT SELECTED`. OVERALL is `PASS` only when the health gate and every selected scenario and re-check passed, and the exit code mirrors it.

### Quick start options

Failure scenarios run only on explicit opt-in.

| Make | Script | Meaning |
|---|---|---|
| `make quickstart` | `poc/quickstart.sh all` | Health gate only, no scenarios |
| `make quickstart SCENARIOS=all` | `poc/quickstart.sh all --scenarios all` | Gate, then every scenario |
| `make quickstart SCENARIOS=1,4,5` | `poc/quickstart.sh all --scenarios 1,4,5` | Gate, then scenarios 1, 4 and 5 |
| `make quickstart CNI=cilium` | `poc/quickstart.sh all --cni cilium` | Same, on Cilium |
| `make scenarios` | `poc/quickstart.sh scenarios` | On an existing cluster: gate, then all scenarios (or the `SCENARIOS` list) |

Script flags:

| Flag | Meaning |
|---|---|
| `--scenarios` or `--scenarios all` | Run every scenario |
| `--scenarios 1,4,5` or `--scenarios=1,4,5` | Run these scenarios, in ascending order, duplicates removed |
| `--with-failures` | Same as `--scenarios all` |
| `--cni kindnet\|cilium` or `--cni=cilium` | Network plugin (same as `CNI`) |

An unknown flag, a missing value, or a scenario number that has no directory in `poc/scenarios/` is a usage error (exit 64 or 2) before anything touches a cluster.

Variables (set them on the `make` line or in the environment):

| Variable | Default | Meaning |
|---|---|---|
| `CNI` | `kindnet` | `kindnet` or `cilium`; anything else is rejected with exit 2 |
| `SCENARIOS` | empty | Unset, empty or `0` runs no scenarios; `all` runs every scenario; `1,3,5` runs a list. A single `1` means scenario 1 only, so use `all` to run everything |
| `KORB_SCENARIOS` | empty | The variable behind `SCENARIOS`; the `--scenarios` flag overrides it |
| `HEALTH_TIMEOUT` | `300` | Seconds to wait for nodes, kube-system pods, and the baseline rollout |
| `GATE_SETTLE_TIMEOUT` | `30` | Seconds the gate lets `korb diagnose` settle to zero findings |
| `RECHECK_TIMEOUT` | `120` | The same waits for the re-check after a revert |
| `VERIFY_TIMEOUT` | `180` | Seconds to wait for korb to report the expected finding |
| `KORB_NO_INSTALL` | unset | `1` never installs anything and only reports what is missing |
| `KORB_BIN_DIR` | `/usr/local/bin` | Where kind, kubectl, and cilium are installed; sudo is used only if it isn't writable |
| `KIND_VERSION` | `v0.27.0` | Pinned kind version |
| `CILIUM_CLI_VERSION` | `v0.20.3` | Pinned cilium-cli version |
| `CILIUM_VERSION` | `1.19.11` | Pinned Cilium version |

The installers verify a sha256 for every download. The kind and cilium-cli checksums for the pinned versions are embedded in `poc/kind-bootstrap.sh`; kubectl's comes from its published `.sha256` file. If you change `CILIUM_CLI_VERSION`, also set `CILIUM_CLI_SHA256`. On a mismatch nothing is installed, and the script prints the expected and actual values.

### Make targets

| Target | What it does |
|---|---|
| `make quickstart` | prereqs, venv, validate, up, health gate, summary; scenarios only with `SCENARIOS=...` |
| `make prereqs` | Checks (and installs unless `KORB_NO_INSTALL=1`) docker, kind, kubectl, and cilium-cli for `CNI=cilium` |
| `make venv` | Creates `.venv` and installs korb |
| `make validate` | Runs `korb validate` |
| `make up` | Creates the cluster only, with no health gate |
| `make healthy` | up plus the full health gate; stop here for a healthy cluster |
| `make health` | Re-runs the health gate on the existing cluster (re-applies only the baseline) |
| `make run-scenarios` | Runs the scenarios selected by `SCENARIOS`; needs a passed gate in the same run |
| `make summary` | Prints the result table of the last run |
| `make scenarios` | Health gate, then all scenarios (or the `SCENARIOS` list), then the summary |
| `make scenario N=4` | Gate, one full apply, verify, revert cycle of scenario 4, then the gate again |
| `make break N=3` | Refuses unless the gate passes; applies scenario 3, shows the diagnosis, and leaves it broken |
| `make revert N=3` | Undoes scenario 3 and re-checks health |
| `make cilium` | `make healthy` on Cilium with Hubble; stops before any breakage |
| `make test` | Runs the test suite |
| `make down` | Deletes the cluster |
| `make clean` | Removes `.venv`, `.korb`, and `examples/.korb` only |
| `make help` | Lists the targets |

Re-running `make quickstart` or `make healthy` on an existing cluster works, and leaves exactly one baseline workload.

### Health gate

Before any `break.yaml` is applied, the gate must pass. It fails loudly at the first problem with the step, what is wrong, and what to do, and prints `HEALTH GATE FAILED`:

- **b.** Every node is Ready and every kube-system pod is Ready (completed job pods are fine), within `HEALTH_TIMEOUT`. On a timeout it lists what is not ready. With Cilium it also requires the Cilium agent, operator, and Hubble relay pods.
- **c.** The baseline workload (`poc/baseline/baseline.yaml`: namespace `korb-baseline`, an nginx Deployment with 2 replicas, a Service with endpoints, and a mounted ConfigMap) is applied with `kubectl apply`, and its rollout completes.
- **d.** `korb diagnose --json` over the whole cluster reports zero findings of any severity. Any finding (rule, severity, target, fix), any probe error, a failing `korb diagnose`, or invalid JSON fails the gate.

The decisions are made by `poc/healthgate.py` (stdlib only), which the scripts call. After each scenario is reverted, the same checks run again (with a wait for leftovers such as terminating namespaces) before the next scenario is applied. Ctrl-C or a TERM signal during a scenario still reverts that scenario first.

### Cilium

The default network plugin is kindnet: it is faster, needs no extra downloads, and works on every Docker host, including old kernels. Cilium is opt-in because it needs a recent kernel with eBPF.

```bash
make cilium                      # healthy cluster on Cilium with Hubble, stops before any breakage
make quickstart CNI=cilium       # the same flow as the default, on Cilium
make healthy CNI=cilium          # or: make up CNI=cilium
make quickstart CNI=cilium SCENARIOS=all
```

With `CNI=cilium`, kind uses `poc/kind-config-cilium.yaml`, which has the same nodes and port mappings as `poc/kind-config.yaml` but sets `networking.disableDefaultCNI: true` and `networking.kubeProxyMode: "none"`. A test keeps the two files in step. The script then creates the cluster, installs Cilium (`cilium install --version 1.19.11 --set kubeProxyReplacement=true --set k8sServiceHost=korb-poc-control-plane --set k8sServicePort=6443 --set operator.replicas=1`), waits for `cilium status`, enables Hubble, waits again, and then waits for the nodes to be Ready. Nodes only become Ready after Cilium is installed. cilium-cli v0.20.3 is installed from a checksum-verified release when it is missing.

Re-running with the same CNI reuses the cluster and skips the Cilium install. If the existing `korb-poc` cluster was built with the other CNI, the script stops and tells you to run `make down` and retry. It reads the CNI from the cluster itself (the `cilium` or `kindnet` DaemonSet in kube-system).

Reach Hubble with:

```bash
cilium hubble ui                 # opens the UI (run `cilium hubble enable --ui` first if it is not enabled)
cilium hubble port-forward &     # then, with the hubble CLI installed: hubble observe
```

**WSL2:** Cilium needs a recent WSL2 kernel with eBPF support. Run `wsl --update` and check `uname -r`; 5.10 is the minimum and newer is recommended. Some advanced features may be flaky on WSL2. If Cilium doesn't come up, fall back to the default kindnet.

Cilium and the scenarios: each `break.yaml` was checked for anything that depends on the network plugin (image pulls, DNS, Service endpoints, OOM, scheduling). All five break at a layer Cilium doesn't change, so each should produce the same finding. The bad image tag (01) and the missing ConfigMap (02) fail in the kubelet and container runtime. The 64 CPU request (03) is decided by the scheduler. The Service selector mismatch (04) is decided by the EndpointSlice controller, not by kube-proxy or Cilium's kube-proxy replacement. The 32Mi memory limit (05) is enforced by the kernel's cgroup. The offline test fixtures cover the engine side with Cilium and Hubble pods present, but I could not run these scenarios on a real Cilium cluster here.

## Commands

| Command | What it does |
|---|---|
| `korb validate` | Validates all config, rules, and probes |
| `korb diagnose [--namespace N] [--json]` | Detects the provider and Kubernetes version, runs matching rules, and prints findings with evidence |
| `korb rules list` | Lists the merged rules |
| `korb rules show <id> [--trace]` | Shows a merged rule; `--trace` shows which layer and file each field came from |
| `korb rules new [--layer L] [--edit]` | Scaffolds a new rule, prompting for required fields (or opening `$EDITOR` with `--edit`), validates it, and appends it to the layer |
| `korb probes new` | Scaffolds a new probe the same way |
| `korb config new` | Scaffolds a new `korb.json` |

## Configuration

Every command starts from `korb.json`, found in this order:

1. `--config <path>`
2. the `KORB_CONFIG` environment variable
3. `./korb.json`

`korb.json` holds pointers only. Apart from `schema_version`, every value is a path or a list of paths, and korb rejects anything else. Relative paths resolve from the directory that contains `korb.json`.

```json
{
  "schema_version": "1",
  "layers": ["examples/layers/builtin", "examples/layers/team"],
  "values": "examples/values",
  "secrets": "examples/secrets",
  "cache_dir": ".korb/cache"
}
```

- **`values/<cluster>.json`** holds cluster-specific data: how to reach the cluster, expected add-ons, and a provider override. It must set `context` (a context of the default kubeconfig), `kubeconfig` (a kubeconfig file; a relative path resolves from the directory that contains `korb.json`), or both.
- **`secrets/<cluster>.json`** holds references only, for example `{"token": "env:KORB_TOKEN"}`.

## Layers

Each layer directory has a `layer.json` manifest:

```json
{"schema_version":"1","name":"team-platform","scope":"team","priority":200,"rules":"rules.d","probes":"probes.d"}
```

| Scope | Default priority |
|---|---|
| `builtin` | 0 |
| `org` | 100 |
| `team` | 200 |
| `cluster` | 300 |
| `session` | 400 |

The higher priority wins. The order of `layers` in `korb.json` doesn't matter, and neither does the order of files inside `rules.d/` and `probes.d/`. If two layers share a priority and set the same field on the same id, validation fails.

### How layers merge

When a higher-priority layer defines an `id` that already exists, it merges into the lower one:

- Objects deep-merge key by key.
- Arrays follow a per-field strategy set in the schema (`x-merge`). `tags`, `refs`, `scope.providers`, and `scope.requires` take the union; `confirm` and `fetch` replace the earlier list.
- `null` deletes a field.
- `{"id":"x","enabled":false}` disables rule `x`.

## Fleets: Cluster API, Flux, and Cilium

`examples/layers/fleet` is an `org` layer for clusters that are built by Cluster API and configured by Flux. Add it to `layers` next to the builtin layer. Each rule requires the resource it inspects, so a rule is skipped on a cluster that doesn't serve that API.

| Rule | Runs against | Reports |
|---|---|---|
| `flux-kustomization-failed` | management cluster | a Kustomization that is not Ready for a reason of its own |
| `flux-kustomization-waiting` | management cluster | a Kustomization that only waits for a dependency (low severity) |
| `flux-helmrelease-failed`, `flux-source-not-ready` | management cluster | a HelmRelease or OCIRepository that is not Ready |
| `capi-control-plane-not-initialized`, `capi-machine-not-running` | management cluster | a Cluster without a control plane, a Machine that is not Running |
| `node-not-ready`, `daemonset-not-fully-ready` | any cluster | a node that is not Ready, a DaemonSet with unready pods |
| `cilium-bgp-peer-down` | workload cluster | a Cilium BGP session that is not established (from `CiliumBGPNodeConfig` status) |

A fleet has one kubeconfig per cluster, so give each cluster a values file that names its kubeconfig and run korb once per cluster:

```json
{"schema_version": "1", "kubeconfig": "../.secrets/kubeconfigs/workload-01"}
```

```bash
korb diagnose --cluster mgmt
korb diagnose --cluster workload-01
```

Nodes created by the Cluster API Docker provider are detected as provider `capd`.

[klu](../klu) uses this layer: its `make diagnose` generates the `korb.json` and values files for the clusters it has built and adds a layer of its own that replaces each `fix` with klu's commands.

## Writing rules

One rule per line in `rules.d/*.jsonl`:

```json
{"schema_version":"1","id":"no-endpoints-selector-mismatch","enabled":true,"severity":"high","title":"Service selects no pods","scope":{"providers":[],"k8s_min":"","k8s_max":"","requires":[]},"match":{"kind":"Service","probe":"service_has_no_endpoints"},"confirm":["selector_matches_no_pods"],"explain":"The Service's selector matches no running pod labels, so it has no endpoints.","fix":"Align spec.selector with the pod template labels.","refs":["https://kubernetes.io/docs/concepts/services-networking/service/"],"tags":["networking","service"],"source":"builtin","author":"","notes":""}
```

- `severity` is `low`, `medium`, `high`, or `critical`.
- An empty string or empty list means "any".
- `match.probe` selects candidates; every probe in `confirm` must also pass.
- Rows nest at most two levels deep; `scope` and `match` are the only objects.

## Writing probes

One probe per line in `probes.d/*.jsonl`:

```json
{"schema_version":"1","id":"service_has_no_endpoints","kind":"Service","fetch":[{"as":"eps","action":"list","resource":"discovery.k8s.io/v1/EndpointSlice","namespace":"{{target.namespace}}","label_selector":"kubernetes.io/service-name={{target.name}}"}],"expr":"eps.all(s, !has(s.endpoints) || size(s.endpoints) == 0)","evidence":["eps"],"notes":""}
```

- `fetch` gathers data using the built-in actions: `get`, `list`, `events`, and `logs`.
- `expr` is a CEL expression that receives `target` (the object being checked) plus each fetch result under its `as` name, and returns a bool.
- `evidence` names the fetch results to show alongside a finding.
- Probes can't run code. New capabilities come from new fetch actions in the engine (`exec`, `dns`, `http`, and `tls` are planned).

## Validation

Validation runs before every command. It checks each file against its JSON Schema (Draft 2020-12) and also catches:

- duplicate ids within a layer
- a `match.probe` or `confirm` entry that names a missing probe
- CEL expressions that don't compile
- priority conflicts between layers
- non-path values in `korb.json`

It stops at the first error and reports the file, line, and field, then exits with code 2:

```
examples/layers/team/rules.d/net.jsonl:12: severity: must be one of low, medium, high, critical
```

Results are cached in `cache_dir` by each file's sha256, so unchanged files are skipped. Use `--no-cache` to force a full check.

## POC scenarios

| # | Breakage | What korb reports |
|---|---|---|
| 01 | Deployment uses an image tag that doesn't exist | ImagePullBackOff: image or tag not found |
| 02 | Pod references a missing ConfigMap | CreateContainerConfigError: ConfigMap missing |
| 03 | Pod requests 64 CPU and 512Gi of memory | Pending/Unschedulable: insufficient resources |
| 04 | Service selects `app: web`, pods are labeled `app: api` | No endpoints: selector mismatch |
| 05 | 32Mi memory limit on a process that allocates 128Mi | OOMKilled: memory limit too low |

Each scenario in `poc/scenarios/` contains `break.yaml`, its rule and probe rows, and `expected.json`. Scenarios are discovered from the `NN-*` directories, so a new directory (such as `06-foo`) is picked up and run in numeric order. Run them all with `make quickstart SCENARIOS=all`, pick some with `SCENARIOS=1,4,5`, or work on one at a time:

```bash
make break N=3       # gate, apply scenario 3, show the diagnosis, leave it broken
make revert N=3      # undo it and re-check health
make scenario N=3    # gate, apply, verify, revert, gate again
```

The lower-level `poc/kind-bootstrap.sh break <n>`, `verify <n>`, and `reset <n>` still work. With the health gate passed and the baseline workload running, korb reports no findings at all.

## Repository layout

```
korb/
  korb/          Python engine (cli, config, loader, validate, merge, cel_eval, fetch, diagnose, scaffold)
  schemas/       JSON Schemas for korb.json, layers, rules, probes, values, and secrets
  examples/      sample korb.json, builtin, team and fleet layers, values, and secrets
  poc/           kind bootstrap script, cluster config, and the five scenarios
  tests/         unit tests, broken fixtures, and end-to-end tests
  docs/          design docs, including POC-SPEC.md
```

## Not in the POC

- A web UI or terminal UI
- Cloud integrations beyond kind
- Session folders, `distill`, rule packs, a SQLite search index, and community rule harvesting

The design leaves room for all of these.
