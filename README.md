# korb

## Quick start

Linux with `make`, `git`, `curl`, `sudo` and Python 3.11+ (with the `venv` module). Docker, kind and
kubectl are installed only if missing.

`make` is required for the commands below. Install it with `sudo apt-get install -y make`
(Debian/Ubuntu) or `sudo dnf install -y make` (Fedora/RHEL). Without make, run
`./poc/quickstart.sh all`, which is exactly what `make quickstart` runs.

The repository is private: you must be authenticated to GitHub (for example `gh auth login`, an SSH
key, or a personal access token) before cloning.

```bash
git clone https://github.com/iancaseydouglas/korb.git
# or over SSH: git clone git@github.com:iancaseydouglas/korb.git
cd korb
make quickstart          # no make: ./poc/quickstart.sh all
```

`./poc/quickstart.sh prereqs` first checks curl, sudo, python3 (3.11+) and python3-venv, prints the
exact install command for anything missing (for example `sudo apt-get install -y python3-venv`) and
stops.

This checks/installs prerequisites, creates `.venv` and installs korb, creates the kind cluster
`korb-poc`, runs `korb validate`, then for each of the 5 scenarios: reset, break, wait (up to
`VERIFY_TIMEOUT`, default 180s) for the failure to be diagnosed, print the finding, check the rule id
from `expected.json`, reset. It is safe to re-run (cluster and venv are reused). Expected ending:

```
#   SCENARIO                 RESULT
1   01-image-pull            PASS
2   02-missing-configmap     PASS
3   03-unschedulable         PASS
4   04-no-endpoints          PASS
5   05-oomkilled             PASS

OVERALL: PASS (5/5)
```

While a scenario runs you see this (scenario 4 shown; `kubectl` output omitted):

```
==> scenario 4: reset, break, diagnose
[korb-poc] reset 04-no-endpoints
[korb-poc] applied 04-no-endpoints in namespace korb-s04-no-endpoints
[HIGH] Service selects no pods (no-endpoints-selector-mismatch)
  target: Service korb-s04-no-endpoints/web
  fix:    Align spec.selector with the pod template labels.
[korb-poc] verify ok: 04-no-endpoints produced the expected rule

==> scenario 4: reset
[korb-poc] reset 04-no-endpoints
```

Any failure names the step (`FAILED at step: ...`) and the command exits non-zero; a failed scenario
shows as FAIL and the run still finishes the rest. If Docker was just installed and your user is not
in the `docker` group yet, the script prints the fix (`newgrp docker`, or log out and in) and stops;
then re-run `make quickstart`. `KORB_NO_INSTALL=1 make prereqs` only reports what is missing.

| Target | What it does |
|---|---|
| `make prereqs` | check/install docker, kind, kubectl; check docker access |
| `make venv` | create `.venv` and `pip install -e '.[dev]'` |
| `make up` | create (or reuse) the kind cluster |
| `make validate` | `korb validate` on `examples/korb.json` |
| `make test` | unit tests (`pytest -q`, no cluster needed) |
| `make scenario N=4` | reset, break, diagnose, check, reset one scenario |
| `make down` | delete the kind cluster (prints that there is nothing to delete, exit 0, if kind or the cluster is absent) |
| `make clean` | remove `.venv`, `.korb` and `examples/.korb` only |

Tear down: `make down` (cluster), then `make clean` (venv and cache).

Diagnoses *why* a Kubernetes cluster is unhealthy, using data-only rules and probes (JSON Lines + CEL).
See `docs/POC-SPEC.md` for the design.

## Running the POC

Setup (Python 3.11+):

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/korb validate --config examples/korb.json
```

Offline (no cluster needed): the tests run `diagnose` against API-shaped fixtures in
`tests/fixtures/clusters/`, and you can try it by hand:

```bash
.venv/bin/korb diagnose --config examples/korb.json --fixture tests/fixtures/clusters/04-no-endpoints.json
.venv/bin/pytest -q
```

On a Linux machine with Docker support (the script installs Docker, kind and kubectl if missing,
and needs `sudo`; `KIND_VERSION` is pinned in the script):

```bash
poc/kind-bootstrap.sh up          # 1 control-plane + 2 workers, host ports 80/443 mapped
poc/kind-bootstrap.sh break 1     # scenarios 1-5, each in its own namespace
poc/kind-bootstrap.sh verify 1    # runs `korb diagnose --json`, checks expected.json's rule id
.venv/bin/korb diagnose --config examples/korb.json --namespace korb-s01-image-pull
poc/kind-bootstrap.sh reset 1     # deletes the scenario namespace
poc/kind-bootstrap.sh down
```

| # | Scenario | Rule id |
|---|---|---|
| 1 | image tag does not exist | `image-pull-not-found` |
| 2 | missing ConfigMap | `missing-configmap` |
| 3 | 64 CPU / 512Gi request | `unschedulable-insufficient-resources` |
| 4 | Service selector matches no pods | `no-endpoints-selector-mismatch` |
| 5 | 32Mi limit, 128Mi allocation | `oomkilled-limit-too-low` |

`tests/test_e2e_kind.py` runs this flow for real and is skipped automatically when `docker`, `kind`
or `kubectl` is not on `PATH`.
