# korb: Proof-of-Concept Spec

> Status: approved 2026-12-08
> Repo: github.com/iancaseydouglas/korb (private)

## 1. What korb is
korb is a CLI that diagnoses *why* a Kubernetes cluster is unhealthy or failing and explains the cause with evidence and a fix. It must work the same on EKS, AKS, GKE, bare metal, and local clusters. It is not a resource browser and not a Lens rebuild.

The POC proves the whole loop on a local kind cluster: load data-only rules and probes, validate them against schemas, run them against a cluster that has been broken on purpose, and name the correct cause.

## 2. Core principles (hard requirements)
1. **Python 3.11+ for v1.** Keep the engine small. A future Go engine must be able to reuse every data file unchanged.
2. **Knowledge is data, not code.** Rules and probes live in JSON Lines (`.jsonl`) drop-in partials. Probe logic is written in CEL expressions. The engine only provides a fixed set of fetch actions.
3. **Single entry point.** Every command starts from `korb.json`, found through `--config <path>`, then `KORB_CONFIG`, then `./korb.json`.
4. **The meta-config holds pointers only.** Every value in `korb.json` is a path to another file or directory, except `schema_version`. It contains no inline data of any kind: no layer settings, team data, values, secrets, or secret references. The schema must reject anything else.
5. **Read-only against clusters.** The POC only reads, except for the scenario manifests that the bootstrap script applies.
6. **Secrets are never stored or printed.** Secret files hold references (`env:NAME`, `file:/path`), which are resolved in memory only.

## 3. Repository layout
```
korb/
  korb/                      # Python package (engine)
    cli.py  config.py  loader.py  validate.py  merge.py  cel_eval.py  fetch.py  diagnose.py  scaffold.py
  schemas/
    config.schema.json       # korb.json
    layer.schema.json        # layer manifest
    rule.schema.json
    probe.schema.json
    values.schema.json
    secrets.schema.json
  examples/
    korb.json
    layers/
      builtin/  layer.json  rules.d/*.jsonl  probes.d/*.jsonl
      team/     layer.json  rules.d/*.jsonl  probes.d/*.jsonl
    values/kind-korb-poc.json
    secrets/kind-korb-poc.json
  poc/
    kind-bootstrap.sh  quickstart.sh  healthgate.py
    kind-config.yaml  kind-config-cilium.yaml
    baseline/baseline.yaml
    scenarios/01-image-pull/ 02-missing-configmap/ 03-unschedulable/ 04-no-endpoints/ 05-oomkilled/
  tests/
  docs/POC-SPEC.md
```

## 4. Data formats

### 4.1 `korb.json`: pointers only
```json
{
  "schema_version": "1",
  "layers": ["examples/layers/builtin", "examples/layers/team"],
  "values": "examples/values",
  "secrets": "examples/secrets",
  "cache_dir": ".korb/cache"
}
```
- Every key except `schema_version` must be a path string or a list of path strings.
- Relative paths resolve from the directory that contains `korb.json`.
- The list order of `layers` does not decide precedence. Precedence comes from each layer's manifest.

### 4.2 Layer manifest: `<layer dir>/layer.json`
```json
{"schema_version":"1","name":"team-platform","scope":"team","priority":200,"rules":"rules.d","probes":"probes.d"}
```
- The allowed `scope` values and their default priorities are `builtin` 0, `org` 100, `team` 200, `cluster` 300, and `session` 400.
- A higher priority wins. If two layers share a priority and set the same field of the same id, validation fails.
- Files inside `rules.d` and `probes.d` load in any order. Filename order has no meaning.

### 4.3 Rule row (one per line in `rules.d/*.jsonl`)
```json
{"schema_version":"1","id":"no-endpoints-selector-mismatch","enabled":true,"severity":"high","title":"Service selects no pods","scope":{"providers":[],"k8s_min":"","k8s_max":"","requires":[]},"match":{"kind":"Service","probe":"service_has_no_endpoints"},"confirm":["selector_matches_no_pods"],"explain":"The Service's selector matches no running pod labels, so it has no endpoints.","fix":"Align spec.selector with the pod template labels.","refs":["https://kubernetes.io/docs/concepts/services-networking/service/"],"tags":["networking","service"],"source":"builtin","author":"","notes":""}
```
- Nesting is at most 2 levels deep, with `scope` and `match` as the only objects.
- `severity` is one of `low`, `medium`, `high`, or `critical`.
- An empty list or empty string means "any".

### 4.4 Probe row (one per line in `probes.d/*.jsonl`)
```json
{"schema_version":"1","id":"service_has_no_endpoints","kind":"Service","fetch":[{"as":"eps","action":"list","resource":"discovery.k8s.io/v1/EndpointSlice","namespace":"{{target.namespace}}","label_selector":"kubernetes.io/service-name={{target.name}}"}],"expr":"eps.all(s, !has(s.endpoints) || size(s.endpoints) == 0)","evidence":["eps"],"notes":""}
```
- The fixed fetch actions for the POC are `get`, `list`, `events`, and `logs`. The design must also leave room for `exec`, `dns`, `http`, and `tls` later.
- `expr` is CEL. It receives `target`, which is the object being checked, plus each fetch result under its `as` name, and it returns a bool.
- Probes can't call code. Anything new needs a new fetch action in the engine.

### 4.5 Values and secrets files
- `values/<cluster>.json` holds cluster-specific data such as the context name or a kubeconfig path, expected add-ons, and the provider override.
- `secrets/<cluster>.json` holds references only, for example `{"token":"env:KORB_TOKEN"}`. They are resolved in memory and never logged.

## 5. Merge semantics
- The same `id` in a higher-priority layer merges into the lower one.
- Objects deep-merge key by key.
- Arrays merge according to a per-field strategy declared in the schema as `x-merge`. `tags`, `refs`, `scope.providers`, and `scope.requires` take the union. `confirm` and `fetch` replace the earlier list.
- `null` deletes a field. A row containing only `{"id":"x","enabled":false}` disables a rule.
- `korb rules show <id> --trace` prints the merged rule and which layer and file each field came from.

## 6. Validation, which runs on every command before anything else
- Every file is checked against its JSON Schema (Draft 2020-12).
- Additional checks: duplicate ids within one layer, a `match.probe` or `confirm` that names a probe that doesn't exist, CEL expressions that don't compile, priority conflicts, and non-path values in `korb.json`.
- It stops at the first error, with the exact file, line, and field, for example `examples/layers/team/rules.d/net.jsonl:12: severity: must be one of low, medium, high, critical`. Exit code 2.
- Results are cached in `cache_dir`, keyed by each file's sha256, so unchanged files are skipped. `--no-cache` forces a full check.

## 7. CLI commands in the POC
| Command | What it does |
|---|---|
| `korb validate` | Runs validation only |
| `korb rules new [--layer L] [--edit]` | Builds a placeholder rule from the schema with every field present and required fields marked. By default it runs an interactive prompt for required fields only, using schema defaults. `--edit` opens `$EDITOR` instead. The row is validated, then appended to the layer's `.jsonl` |
| `korb probes new`, `korb config new` | The same as `rules new`, for probes and `korb.json` (pointers only) |
| `korb rules list`, `korb rules show <id> [--trace]` | Inspects the merged rules |
| `korb diagnose [--namespace N]` | Detects the provider and version, runs the matching rules, and prints findings with evidence. `--json` gives machine-readable output |

Suggested libraries, to confirm during the open questions: `typer` for the CLI, `jsonschema`, `cel-python` (or `celpy`), the official `kubernetes` client, and `questionary` for prompts.

## 8. kind bootstrap: `poc/kind-bootstrap.sh` (Linux, idempotent)
1. Install Docker if it's missing (`curl -fsSL https://get.docker.com | sh`) and add the user to the `docker` group.
2. Install kind with its version pinned in the script: `curl -Lo kind https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-linux-amd64`, then `chmod +x` it and move it to `/usr/local/bin`.
3. Install kubectl: `curl -LO "https://dl.k8s.io/release/$(curl -Ls https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl"`, then `sudo install` it.
4. `kind-config.yaml` defines 1 control-plane node and 2 workers, and maps host ports 80 and 443 to the control plane.
5. Subcommands: `up` (`kind create cluster --name korb-poc --config poc/kind-config.yaml`, then `kind export kubeconfig --name korb-poc`), `down`, `break <n>`, `reset <n>`, and `verify <n>`.

## 9. The five broken-on-purpose scenarios
| # | Breakage | Expected korb finding |
|---|---|---|
| 01 | Deployment uses a tag that doesn't exist | ImagePullBackOff because the image or tag is not found |
| 02 | Pod references a ConfigMap that doesn't exist | CreateContainerConfigError because the ConfigMap is missing |
| 03 | Pod requests 64 CPU and 512Gi of memory | Pending and Unschedulable because of insufficient resources |
| 04 | Service selector `app: web` while the pods are labeled `app: api` | No endpoints because of a selector mismatch |
| 05 | Memory limit of 32Mi on a process that allocates 128Mi | OOMKilled because the memory limit is too low |

Each scenario folder holds `break.yaml`, the rule and probe rows for it (placed in the builtin layer), and `expected.json`.

## 10. Acceptance criteria
- `korb validate` passes on `examples/` and fails with the correct file, line, and field on a set of deliberately broken fixtures in `tests/`.
- A `korb.json` that contains any non-pointer value is rejected.
- For each scenario, `poc/kind-bootstrap.sh break <n>` followed by `korb diagnose --json` must include the expected rule id. With the cluster healthy, no high or critical findings appear.
- A second run of `korb validate` with no changes skips every file through the cache.
- No secret value ever appears in output, logs, or the cache.

## 11. Non-goals for the POC
- No web UI and no terminal UI.
- No cloud integrations beyond kind.
- No session folders, `distill`, rule packs, SQLite search index, or community harvesting yet. Keep the design open for all of them.

## 12. Build order
Ian approved the spec on 2026-12-08. Build in this order:
1. **Core:** the schemas in `schemas/`, `config.py` (the `korb.json` loader and layer resolution), `loader.py`, `merge.py`, `validate.py`, the example data in `examples/`, and their unit tests, including the deliberately broken fixtures.
2. **Engine and CLI:** the CEL evaluator (`cel_eval.py`), the fetch actions (`fetch.py`), `diagnose.py`, `scaffold.py` (`rules new` and friends), and `cli.py`, with unit tests.
3. **POC cluster:** `poc/kind-bootstrap.sh`, `poc/kind-config.yaml`, all five scenarios (01 to 05, including 04) with their rule and probe rows and `expected.json`, and the end-to-end tests.
4. **The end-to-end test** covers bring-up, each breakage, diagnosis, and the acceptance checks in section 10.

## 13. Open questions
- Should the rule fields stay as in 4.3, or should `match` become flat fields?
- Should `k8s_min` and `k8s_max` stay as two fields, or become one range string?
- Which CEL library: `cel-python` or something else?
- Should findings include confidence scores in v1?
- Is the name `korb` free on PyPI?
- Should a layer be allowed to point outside the repo, for example to a team's directory in another git repo?

## 14. Cilium option and health gate (addendum to section 8)

### 14.1 Network plugin
- `CNI=kindnet` (default) or `CNI=cilium`; anything else is rejected with exit code 2. kindnet stays the default because it is faster, needs no extra downloads, and works on every Docker host. Cilium is opt-in because it needs a recent kernel with eBPF (on WSL2: `wsl --update`, kernel 5.10 or newer).
- `poc/kind-config-cilium.yaml` has the same nodes and port mappings as `kind-config.yaml` plus `networking.disableDefaultCNI: true` and `networking.kubeProxyMode: "none"`. A test asserts that the two files differ only in that block.
- Cilium is installed with pinned versions (cilium-cli v0.20.3, Cilium 1.19.11, overridable through `CILIUM_CLI_VERSION` and `CILIUM_VERSION`): `cilium install --version 1.19.11 --set kubeProxyReplacement=true --set k8sServiceHost=korb-poc-control-plane --set k8sServicePort=6443 --set operator.replicas=1`, then `cilium status --wait`, `cilium hubble enable`, `cilium status --wait`, and finally a wait for all nodes to be Ready.
- kind, kubectl, and cilium-cli downloads are architecture-aware (amd64, arm64) and verified against a sha256 before they are installed. `KORB_BIN_DIR` sets the install directory, and `KORB_NO_INSTALL=1` forbids installing anything.
- An existing `korb-poc` cluster is reused when its CNI (read from its kube-system DaemonSets) matches the request. If it doesn't, the script fails and says to run `make down`.

### 14.2 Health gate
Nothing is broken until the gate passes: (a) prerequisites, venv, `korb validate`, and the cluster are up; (b) every node and every kube-system pod is Ready (plus the Cilium and Hubble pods for Cilium); (c) the baseline workload in `poc/baseline/baseline.yaml` is applied and rolled out; (d) `korb diagnose --json` over the whole cluster reports zero findings of any severity. The decision logic is in the stdlib-only `poc/healthgate.py`.

A plain `make quickstart` stops after the gate. Scenarios run only on opt-in (`SCENARIOS=...`, `--scenarios`, `--with-failures`, or `make scenarios`). Each selected scenario is applied, verified, reverted, and followed by the same health check. A failed re-check stops the run, and the unrun scenarios are reported as NOT RUN.
