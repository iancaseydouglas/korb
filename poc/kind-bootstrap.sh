#!/usr/bin/env bash
# korb POC cluster bootstrap (Linux, idempotent).
#   kind-bootstrap.sh prereqs | up | down | break <n> | reset <n> | verify <n>
#                     | list-scenarios | config | cni | install <kind|kubectl|cilium>
#                     | wait-ready | baseline | health | recheck
# Environment:
#   CNI=kindnet|cilium     network plugin for the cluster (default kindnet)
#   KORB_NO_INSTALL=1      never install anything; report what is missing
#   KORB_BIN_DIR           where kind/kubectl/cilium get installed (default /usr/local/bin)
#   KIND_VERSION, CILIUM_CLI_VERSION, CILIUM_VERSION   pinned tool versions (overridable)
set -euo pipefail

# ---- pinned versions and checksums -------------------------------------------------
KIND_VERSION="${KIND_VERSION:-v0.27.0}"
CILIUM_CLI_VERSION="${CILIUM_CLI_VERSION:-v0.20.3}"
CILIUM_VERSION="${CILIUM_VERSION:-1.19.11}"

# sha256 of the artifacts for the versions above. A different *_VERSION needs its own
# checksum: KIND_SHA256 / CILIUM_CLI_SHA256 (kind falls back to its published .sha256sum).
KIND_PINNED_VERSION="v0.27.0"
KIND_PINNED_SHA256_AMD64="a6875aaea358acf0ac07786b1a6755d08fd640f4c79b7a2e46681cc13f49a04b"
CILIUM_CLI_PINNED_VERSION="v0.20.3"
CILIUM_CLI_PINNED_SHA256_AMD64="b987ad0d195310d3fc96553aa7bcd41d1e97b64713ecdfee3eb48dd27e1ec7d7"
CILIUM_CLI_PINNED_SHA256_ARM64="fa1bd66b407ec205e88746fc0b17590a247f255bf71bb9dfb0008b14d158f68d"

CLUSTER_NAME="korb-poc"
CNI="${CNI:-kindnet}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
SCENARIOS_DIR="$SCRIPT_DIR/scenarios"
BASELINE_FILE="$SCRIPT_DIR/baseline/baseline.yaml"
BASELINE_NS="korb-baseline"
BASELINE_DEPLOY="baseline-web"
KORB_BIN="${KORB_BIN:-$ROOT/.venv/bin/korb}"
KORB_CONFIG_PATH="${KORB_CONFIG:-$ROOT/examples/korb.json}"
KORB_BIN_DIR="${KORB_BIN_DIR:-/usr/local/bin}"
VERIFY_TIMEOUT="${VERIFY_TIMEOUT:-180}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-300}"
GATE_SETTLE_TIMEOUT="${GATE_SETTLE_TIMEOUT:-30}"
RECHECK_TIMEOUT="${RECHECK_TIMEOUT:-120}"
NODE_READY_TIMEOUT="${NODE_READY_TIMEOUT:-180}"
CILIUM_WAIT="${CILIUM_WAIT:-300s}"
POLL="${KORB_POLL_INTERVAL:-5}"

log() { printf '[korb-poc] %s\n' "$*" >&2; }
die() { log "error: $*"; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi

NO_INSTALL="${KORB_NO_INSTALL:-0}"

TMPDIRS=()
cleanup_tmp() {
  local d
  for d in ${TMPDIRS[@]+"${TMPDIRS[@]}"}; do rm -rf "$d"; done
}
trap cleanup_tmp EXIT
make_tmp() { local d; d="$(mktemp -d)"; TMPDIRS+=("$d"); printf '%s' "$d"; }

validate_cni() {
  case "$CNI" in
    kindnet|cilium) ;;
    *) log "error: unsupported CNI '${CNI}': use CNI=kindnet (default) or CNI=cilium"; exit 2 ;;
  esac
}

gate() { python3 "$SCRIPT_DIR/healthgate.py" "$@"; }
kctl() { kubectl --context "kind-${CLUSTER_NAME}" "$@"; }
cilium_cli() { cilium "$@" --context "kind-${CLUSTER_NAME}"; }

# ---- installers ----------------------------------------------------------------------

# Report a missing tool and stop when installs are disabled.
refuse_install() {
  if [ "$NO_INSTALL" = "1" ]; then
    die "$1 is not installed and KORB_NO_INSTALL=1 forbids installing it; install $1 and re-run"
  fi
}

host_arch() {
  case "$(uname -m)" in
    x86_64|amd64) printf 'amd64' ;;
    aarch64|arm64) printf 'arm64' ;;
    *) die "unsupported CPU architecture '$(uname -m)': only x86_64 (amd64) and aarch64 (arm64) are supported" ;;
  esac
}

# Fail unless FILE has the sha256 WANT. Prints expected and actual on mismatch.
verify_sha256() {
  local file="$1" want="$2" what="$3" got
  want="$(printf '%s' "$want" | tr 'A-F' 'a-f')"
  if ! [[ "$want" =~ ^[0-9a-f]{64}$ ]]; then
    die "no valid sha256 available for ${what} (got '${want}'); refusing to install it unverified"
  fi
  if (cd "$(dirname "$file")" && printf '%s  %s\n' "$want" "$(basename "$file")" | sha256sum -c - >/dev/null 2>&1); then
    log "checksum ok: ${what}"
    return 0
  fi
  got="$(sha256sum "$file" | cut -d' ' -f1)"
  log "error: checksum mismatch for ${what}"
  log "  expected: ${want}"
  log "  actual:   ${got}"
  die "refusing to install ${what}; nothing was installed"
}

# Install SRC as KORB_BIN_DIR/NAME, using sudo only when the directory is not writable.
bin_install() {
  local src="$1" name="$2" dir="$KORB_BIN_DIR" use_sudo=""
  if [ -d "$dir" ] && [ -w "$dir" ]; then
    :
  elif [ ! -d "$dir" ] && [ -w "$(dirname "$dir")" ]; then
    mkdir -p "$dir"
  else
    [ -n "$SUDO" ] || die "cannot write to $dir"
    have sudo || die "sudo is needed to write to $dir (or set KORB_BIN_DIR to a writable directory)"
    use_sudo="$SUDO"
    $use_sudo mkdir -p "$dir"
  fi
  $use_sudo install -m 0755 "$src" "$dir/$name"
  log "installed $dir/$name"
  case ":$PATH:" in *":$dir:"*) ;; *) log "note: $dir is not on PATH" ;; esac
}

install_docker() {
  if have docker; then return; fi
  refuse_install docker
  have curl || die "curl is required to install docker"
  log "installing Docker"
  curl -fsSL https://get.docker.com | $SUDO sh
  if [ -n "${USER:-}" ]; then $SUDO usermod -aG docker "$USER" || true; fi
}

# First field of a published checksum file (".sha256" holds only the hash, ".sha256sum" "hash  name").
fetch_published_sha() {
  local url="$1" out="$2"
  curl -fsSL -o "$out" "$url" || die "could not download checksum file $url"
  head -n 1 "$out" | cut -d' ' -f1 | tr -d '[:space:]'
}

install_kind() {
  if have kind; then return; fi
  refuse_install kind
  have curl || die "curl is required to install kind"
  local arch tmp url want
  arch="$(host_arch)"
  url="https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-linux-${arch}"
  tmp="$(make_tmp)"
  log "installing kind ${KIND_VERSION} (${arch})"
  curl -fsSL -o "$tmp/kind" "$url" || die "could not download $url"
  if [ -n "${KIND_SHA256:-}" ]; then
    want="$KIND_SHA256"
  elif [ "$KIND_VERSION" = "$KIND_PINNED_VERSION" ] && [ "$arch" = "amd64" ]; then
    want="$KIND_PINNED_SHA256_AMD64"
  else
    want="$(fetch_published_sha "${url}.sha256sum" "$tmp/kind.sha256sum")"
  fi
  verify_sha256 "$tmp/kind" "$want" "kind ${KIND_VERSION} linux-${arch}"
  bin_install "$tmp/kind" kind
}

install_kubectl() {
  if have kubectl; then return; fi
  refuse_install kubectl
  have curl || die "curl is required to install kubectl"
  local arch tmp ver base want
  arch="$(host_arch)"
  tmp="$(make_tmp)"
  ver="${KUBECTL_VERSION:-}"
  if [ -z "$ver" ]; then ver="$(curl -fsSL https://dl.k8s.io/release/stable.txt)" || die "could not look up the stable kubectl version"; fi
  base="https://dl.k8s.io/release/${ver}/bin/linux/${arch}/kubectl"
  log "installing kubectl ${ver} (${arch})"
  curl -fsSL -o "$tmp/kubectl" "$base" || die "could not download $base"
  want="$(fetch_published_sha "${base}.sha256" "$tmp/kubectl.sha256")"
  verify_sha256 "$tmp/kubectl" "$want" "kubectl ${ver} linux-${arch}"
  bin_install "$tmp/kubectl" kubectl
}

install_cilium_cli() {
  if have cilium; then return; fi
  refuse_install "cilium (cilium-cli)"
  have curl || die "curl is required to install cilium-cli"
  have tar || die "tar is required to install cilium-cli"
  local arch tmp want name url
  arch="$(host_arch)"
  name="cilium-linux-${arch}.tar.gz"
  url="https://github.com/cilium/cilium-cli/releases/download/${CILIUM_CLI_VERSION}/${name}"
  if [ -n "${CILIUM_CLI_SHA256:-}" ]; then
    want="$CILIUM_CLI_SHA256"
  elif [ "$CILIUM_CLI_VERSION" = "$CILIUM_CLI_PINNED_VERSION" ]; then
    if [ "$arch" = "amd64" ]; then want="$CILIUM_CLI_PINNED_SHA256_AMD64"; else want="$CILIUM_CLI_PINNED_SHA256_ARM64"; fi
  else
    die "no pinned checksum for cilium-cli ${CILIUM_CLI_VERSION}; set CILIUM_CLI_SHA256 to the sha256 of ${name} or use the pinned ${CILIUM_CLI_PINNED_VERSION}"
  fi
  tmp="$(make_tmp)"
  log "installing cilium-cli ${CILIUM_CLI_VERSION} (${arch})"
  curl -fsSL -o "$tmp/$name" "$url" || die "could not download $url"
  verify_sha256 "$tmp/$name" "$want" "cilium-cli ${CILIUM_CLI_VERSION} ${name}"
  mkdir "$tmp/x"
  tar -xzf "$tmp/$name" -C "$tmp/x" cilium || die "cilium binary not found in ${name}"
  bin_install "$tmp/x/cilium" cilium
}

require_docker_access() {
  local err
  if err="$(docker info 2>&1 >/dev/null)"; then return; fi
  if printf '%s' "$err" | grep -qi 'permission denied'; then
    log "error: docker is installed but your user cannot access it (not in the docker group yet)."
    log "fix: run 'sudo usermod -aG docker \$USER' (if not done), then either"
    log "       newgrp docker      # in this shell, or"
    log "       log out and back in"
    log "     and re-run the same command."
  else
    log "error: docker is installed but the daemon is not reachable: ${err}"
    log "fix: start it with 'sudo systemctl start docker', then re-run."
  fi
  exit 1
}

cmd_prereqs() {
  install_docker
  install_kind
  install_kubectl
  if [ "$CNI" = "cilium" ]; then install_cilium_cli; fi
  require_docker_access
  if [ "$CNI" = "cilium" ]; then
    log "prerequisites ok: docker, kind, kubectl, cilium-cli"
  else
    log "prerequisites ok: docker, kind, kubectl"
  fi
}

cmd_install() {
  case "${1:-}" in
    kind) install_kind ;;
    kubectl) install_kubectl ;;
    cilium) install_cilium_cli ;;
    *) log "usage: install kind | kubectl | cilium"; exit 64 ;;
  esac
}

# ---- scenarios -----------------------------------------------------------------------

# Scenario directory names (NN-name), sorted by their numeric prefix.
list_scenarios() {
  local d base
  for d in "$SCENARIOS_DIR"/*/; do
    [ -d "$d" ] || continue
    base="$(basename "$d")"
    [[ "$base" =~ ^([0-9]+)- ]] || continue
    printf '%s %s\n' "$((10#${BASH_REMATCH[1]}))" "$base"
  done | sort -n -k1,1 | cut -d' ' -f2
}

scenario_dir() {
  local n="${1:-}" d base
  [[ "$n" =~ ^[0-9]+$ ]] || die "scenario number required (see: $(basename "$0") list-scenarios)"
  for d in "$SCENARIOS_DIR"/*/; do
    [ -d "$d" ] || continue
    base="$(basename "$d")"
    if [[ "$base" =~ ^([0-9]+)- ]] && [ "$((10#${BASH_REMATCH[1]}))" -eq "$((10#$n))" ]; then
      printf '%s\n' "${d%/}"
      return 0
    fi
  done
  die "no scenario $(printf '%02d' "$((10#$n))")"
}

scenario_namespace() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["namespace"])' "$1/expected.json"
}

# ---- cluster -------------------------------------------------------------------------

cluster_exists() {
  local clusters
  clusters="$(kind get clusters 2>/dev/null || true)"
  printf '%s\n' "$clusters" | grep -qx "$CLUSTER_NAME"
}

kind_config_path() {
  if [ "$CNI" = "cilium" ]; then printf '%s' "$SCRIPT_DIR/kind-config-cilium.yaml"
  else printf '%s' "$SCRIPT_DIR/kind-config.yaml"; fi
}

# kindnet | cilium | unknown, read from the cluster itself (its kube-system DaemonSets).
cluster_cni() {
  local out
  out="$(kctl -n kube-system get daemonsets -o json 2>&1)" \
    || die "cannot read DaemonSets from cluster ${CLUSTER_NAME}: ${out}"
  printf '%s' "$out" | gate cni
}

check_existing_cni() {
  local found
  found="$(cluster_cni)"
  if [ "$found" = "$CNI" ]; then return 0; fi
  if [ "$found" = "unknown" ] && [ "$CNI" = "cilium" ]; then
    log "cluster ${CLUSTER_NAME} has no CNI installed yet; continuing with cilium"
    return 0
  fi
  log "error: cluster ${CLUSTER_NAME} already exists but was built with CNI '${found}', and CNI=${CNI} was requested."
  log "fix: run 'make down' (or 'poc/kind-bootstrap.sh down') to delete it, then retry with CNI=${CNI}."
  exit 1
}

setup_cilium() {
  if kctl -n kube-system get daemonset cilium >/dev/null 2>&1; then
    log "cilium already installed in ${CLUSTER_NAME}; skipping install"
  else
    log "installing Cilium ${CILIUM_VERSION}"
    cilium_cli install --version "$CILIUM_VERSION" \
      --set kubeProxyReplacement=true \
      --set "k8sServiceHost=${CLUSTER_NAME}-control-plane" \
      --set k8sServicePort=6443 \
      --set operator.replicas=1
  fi
  cilium_cli status --wait --wait-duration "$CILIUM_WAIT"
  if kctl -n kube-system get deployment hubble-relay >/dev/null 2>&1; then
    log "hubble already enabled; skipping"
  else
    log "enabling Hubble"
    cilium_cli hubble enable
    cilium_cli status --wait --wait-duration "$CILIUM_WAIT"
  fi
}

cmd_up() {
  cmd_prereqs
  if cluster_exists; then
    log "cluster ${CLUSTER_NAME} already exists"
    kind export kubeconfig --name "$CLUSTER_NAME"
    check_existing_cni
  else
    kind create cluster --name "$CLUSTER_NAME" --config "$(kind_config_path)"
    kind export kubeconfig --name "$CLUSTER_NAME"
  fi
  # With Cilium the nodes only become Ready once the CNI is installed.
  if [ "$CNI" = "cilium" ]; then setup_cilium; fi
  kctl wait --for=condition=Ready nodes --all --timeout="${NODE_READY_TIMEOUT}s"
}

cmd_down() {
  have kind || { log "kind is not installed, so there is no cluster ${CLUSTER_NAME} to delete; nothing to do"; return 0; }
  if cluster_exists; then kind delete cluster --name "$CLUSTER_NAME"; else log "cluster ${CLUSTER_NAME} not present; nothing to delete"; fi
}

# ---- health gate ---------------------------------------------------------------------

GATE_LABEL="HEALTH GATE"

gate_fail() {
  local step="$1" detail="$2"
  log "${GATE_LABEL} FAILED at step ${step}"
  while IFS= read -r line; do log "  ${line}"; done <<<"$detail"
  log "what to do: fix the problem above (inspect with 'kubectl --context kind-${CLUSTER_NAME} get pods -A'), then re-run 'make health'; or start clean with 'make down' and 'make healthy'."
  exit 1
}

# Succeeds when every node and every kube-system pod is ready; READY_REPORT holds the details.
READY_REPORT=""
cluster_ready() {
  local nj pj out rc=0 req=()
  READY_REPORT=""
  if [ "$CNI" = "cilium" ]; then
    req=(--require '^cilium-[a-z0-9]+$' --require '^cilium-operator-' --require '^hubble-relay-')
  fi
  if ! nj="$(kctl get nodes -o json 2>&1)"; then READY_REPORT="kubectl get nodes failed: ${nj}"; return 1; fi
  out="$(printf '%s' "$nj" | gate nodes)" || rc=1
  READY_REPORT="$out"
  if ! pj="$(kctl -n kube-system get pods -o json 2>&1)"; then
    READY_REPORT="${READY_REPORT}"$'\n'"kubectl get pods -n kube-system failed: ${pj}"; return 1
  fi
  out="$(printf '%s' "$pj" | gate pods ${req[@]+"${req[@]}"})" || rc=1
  READY_REPORT="${READY_REPORT}"$'\n'"${out}"
  return "$rc"
}

wait_ready() {
  local timeout="$1" deadline
  deadline=$((SECONDS + timeout))
  log "waiting up to ${timeout}s for all nodes and kube-system pods to be Ready"
  while true; do
    if cluster_ready; then log "all nodes and kube-system pods are Ready"; return 0; fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      gate_fail "b (nodes and kube-system pods ready)" \
        "timed out after ${timeout}s; not ready:"$'\n'"$(printf '%s\n' "$READY_REPORT" | grep -E '^(FAIL|kubectl)' || true)"
    fi
    sleep "$POLL"
  done
}

baseline_wait() {
  local timeout="$1"
  if ! kctl -n "$BASELINE_NS" rollout status "deployment/${BASELINE_DEPLOY}" --timeout="${timeout}s"; then
    gate_fail "c (baseline workload ready)" "deployment ${BASELINE_NS}/${BASELINE_DEPLOY} is not rolled out within ${timeout}s"
  fi
}

baseline_apply() {
  [ -f "$BASELINE_FILE" ] || gate_fail "c (baseline workload)" "missing $BASELINE_FILE"
  kctl apply -f "$BASELINE_FILE" || gate_fail "c (baseline workload)" "kubectl apply of the baseline failed"
}

# Poll korb diagnose over the whole cluster until it reports zero findings or the timeout expires.
diagnose_gate() {
  local timeout="$1" deadline out rc report
  [ -x "$KORB_BIN" ] || gate_fail "d (korb diagnose)" "korb not found at $KORB_BIN (run 'make venv' or set KORB_BIN)"
  out="$(make_tmp)"
  deadline=$((SECONDS + timeout))
  while true; do
    rc=0
    "$KORB_BIN" diagnose --json --config "$KORB_CONFIG_PATH" >"$out/diag.json" 2>"$out/diag.err" || rc=$?
    if [ "$rc" -ne 0 ]; then
      gate_fail "d (korb diagnose)" "korb diagnose failed with exit ${rc}:"$'\n'"$(cat "$out/diag.err")"
    fi
    rc=0
    report="$(gate findings "$out/diag.json")" || rc=$?
    if [ "$rc" -eq 0 ]; then log "korb diagnose: 0 findings"; return 0; fi
    case "$report" in
      FAIL*) gate_fail "d (korb diagnose output)" "$report" ;;
    esac
    if [ "$SECONDS" -ge "$deadline" ]; then
      gate_fail "d (korb diagnose must report 0 findings)" "$report"
    fi
    sleep "$POLL"
  done
}

cmd_wait_ready() { wait_ready "$HEALTH_TIMEOUT"; }

cmd_baseline() {
  baseline_apply
  baseline_wait "$HEALTH_TIMEOUT"
}

cmd_health() {
  GATE_LABEL="HEALTH GATE"
  if ! have kind || ! cluster_exists; then
    gate_fail "a (cluster)" "cluster ${CLUSTER_NAME} not found; run 'make healthy' (or 'make up') first"
  fi
  kind export kubeconfig --name "$CLUSTER_NAME"
  wait_ready "$HEALTH_TIMEOUT"
  baseline_apply
  baseline_wait "$HEALTH_TIMEOUT"
  diagnose_gate "$GATE_SETTLE_TIMEOUT"
  log "HEALTH GATE PASSED: nodes, kube-system, baseline workload and korb diagnose (0 findings)"
}

# After a scenario was reverted: everything must be healthy again (with a wait for leftovers).
cmd_recheck() {
  GATE_LABEL="HEALTH RE-CHECK"
  wait_ready "$RECHECK_TIMEOUT"
  baseline_wait "$RECHECK_TIMEOUT"
  diagnose_gate "$RECHECK_TIMEOUT"
  log "HEALTH RE-CHECK PASSED"
}

# ---- break / reset / verify ------------------------------------------------------------

cmd_break() {
  local dir; dir="$(scenario_dir "${1:-}")"
  kctl apply -f "$dir/break.yaml"
  log "applied $(basename "$dir") in namespace $(scenario_namespace "$dir")"
}

cmd_reset() {
  local dir ns; dir="$(scenario_dir "${1:-}")"; ns="$(scenario_namespace "$dir")"
  kctl delete namespace "$ns" --ignore-not-found --wait=true
  log "reset $(basename "$dir")"
}

# One poll: succeeds when diagnose output lists the expected rule id for the expected target.
check_findings() {
  local expected="$1" out="$2"
  python3 - "$expected" "$out" <<'PY'
import json, sys
exp = json.load(open(sys.argv[1]))
found = json.load(open(sys.argv[2]))
want = exp["target"]
for f in found.get("findings", []):
    if f.get("rule") != exp["rule_id"]:
        continue
    t = f.get("target", {})
    if t.get("kind") != want["kind"]:
        continue
    if "name" in want and t.get("name") != want["name"]:
        continue
    if "name_prefix" in want and not t.get("name", "").startswith(want["name_prefix"]):
        continue
    t = f.get("target", {})
    print("[%s] %s (%s)" % (f["severity"].upper(), f["title"], f["rule"]), file=sys.stderr)
    print("  target: %s %s/%s" % (t.get("kind"), t.get("namespace", "-"), t.get("name")), file=sys.stderr)
    print("  fix:    %s" % f.get("fix", ""), file=sys.stderr)
    sys.exit(0)
sys.exit(1)
PY
}

cmd_verify() {
  local dir ns expected out deadline
  dir="$(scenario_dir "${1:-}")"; ns="$(scenario_namespace "$dir")"; expected="$dir/expected.json"
  [ -x "$KORB_BIN" ] || die "korb not found at $KORB_BIN (set KORB_BIN)"
  out="$(make_tmp)/diag.json"
  deadline=$((SECONDS + VERIFY_TIMEOUT))
  while true; do
    if "$KORB_BIN" diagnose --json --config "$KORB_CONFIG_PATH" --namespace "$ns" >"$out" \
        && check_findings "$expected" "$out"; then
      log "verify ok: $(basename "$dir") produced the expected rule"
      return 0
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      log "verify failed: expected rule not found within ${VERIFY_TIMEOUT}s"
      return 1
    fi
    sleep "$POLL"
  done
}

usage() {
  cat >&2 <<EOF
usage: $(basename "$0") prereqs | up | down | break <n> | reset <n> | verify <n> | list-scenarios | config | cni | install <kind|kubectl|cilium> | wait-ready | baseline | health | recheck
EOF
  exit 64
}

main() {
  local sub="${1:-}"
  [ $# -gt 0 ] && shift
  validate_cni
  case "$sub" in
    prereqs) cmd_prereqs ;;
    up) cmd_up ;;
    down) cmd_down ;;
    break) cmd_break "$@" ;;
    reset) cmd_reset "$@" ;;
    verify) cmd_verify "$@" ;;
    list-scenarios) list_scenarios ;;
    config) kind_config_path; printf '\n' ;;
    cni) cluster_cni ;;
    install) cmd_install "$@" ;;
    wait-ready) cmd_wait_ready ;;
    baseline) cmd_baseline ;;
    health) cmd_health ;;
    recheck) cmd_recheck ;;
    *) usage ;;
  esac
}

main "$@"
