
<h1 align="center">korb</h1>


<p align="center">
  <img src="assets/korb-logo.webp" width="512" alt="korb">
</p>

**korb looks deep into your Kubernetes cluster and sees *why* it is broken.** 


korb is a CLI that diagnoses unhealthy or failing workloads and explains the cause with evidence and a fix. It works the same on EKS, AKS, GKE, bare metal, and local clusters.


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

Bring up the POC cluster, break it on purpose, and let korb find the cause:

```bash
poc/kind-bootstrap.sh up          # create the korb-poc kind cluster
poc/kind-bootstrap.sh break 04    # apply scenario 04: Service selector mismatch
korb diagnose                     # find and explain the problem
poc/kind-bootstrap.sh reset 04    # undo the breakage
poc/kind-bootstrap.sh down        # delete the cluster
```

`kind-bootstrap.sh` is idempotent and runs on Linux. If they're missing, it installs Docker, a pinned version of kind, and kubectl. The cluster has one control-plane node and two workers, with host ports 80 and 443 mapped to the control plane.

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

- **`values/<cluster>.json`** holds cluster-specific data, such as the context name, expected add-ons, and a provider override.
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

Each scenario in `poc/scenarios/` contains `break.yaml`, its rule and probe rows, and `expected.json`. Apply one with `poc/kind-bootstrap.sh break <n>`, check it with `verify <n>`, and undo it with `reset <n>`. On a healthy cluster, korb reports no high or critical findings.

## Repository layout

```
korb/
  korb/          Python engine (cli, config, loader, validate, merge, cel_eval, fetch, diagnose, scaffold)
  schemas/       JSON Schemas for korb.json, layers, rules, probes, values, and secrets
  examples/      sample korb.json, builtin and team layers, values, and secrets
  poc/           kind bootstrap script, cluster config, and the five scenarios
  tests/         unit tests, broken fixtures, and end-to-end tests
  docs/          design docs, including POC-SPEC.md
```

## Not in the POC

- A web UI or terminal UI
- Cloud integrations beyond kind
- Session folders, `distill`, rule packs, a SQLite search index, and community rule harvesting

The design leaves room for all of these.
