#!/usr/bin/env bash
# korb POC cluster bootstrap (Linux, idempotent).
#   kind-bootstrap.sh prereqs | up | down | break <n> | reset <n> | verify <n>
# KORB_NO_INSTALL=1 skips installing anything and only reports what is missing.
set -euo pipefail

KIND_VERSION="${KIND_VERSION:-v0.27.0}"
CLUSTER_NAME="korb-poc"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
KORB_BIN="${KORB_BIN:-$ROOT/.venv/bin/korb}"
KORB_CONFIG_PATH="${KORB_CONFIG:-$ROOT/examples/korb.json}"
VERIFY_TIMEOUT="${VERIFY_TIMEOUT:-180}"

log() { printf '[korb-poc] %s\n' "$*" >&2; }
die() { log "error: $*"; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi

NO_INSTALL="${KORB_NO_INSTALL:-0}"

# Report a missing tool and stop when installs are disabled.
refuse_install() {
  if [ "$NO_INSTALL" = "1" ]; then
    die "$1 is not installed and KORB_NO_INSTALL=1 forbids installing it; install $1 and re-run"
  fi
}

install_docker() {
  if have docker; then return; fi
  refuse_install docker
  have curl || die "curl is required to install docker"
  log "installing Docker"
  curl -fsSL https://get.docker.com | $SUDO sh
  if [ -n "${USER:-}" ]; then $SUDO usermod -aG docker "$USER" || true; fi
}

install_kind() {
  if have kind; then return; fi
  refuse_install kind
  log "installing kind ${KIND_VERSION}"
  local tmp
  tmp="$(mktemp -d)"
  curl -fsSLo "$tmp/kind" "https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-linux-amd64"
  chmod +x "$tmp/kind"
  $SUDO mv "$tmp/kind" /usr/local/bin/kind
  rmdir "$tmp"
}

install_kubectl() {
  if have kubectl; then return; fi
  refuse_install kubectl
  log "installing kubectl"
  local tmp ver
  tmp="$(mktemp -d)"
  ver="$(curl -fsSL https://dl.k8s.io/release/stable.txt)"
  curl -fsSLo "$tmp/kubectl" "https://dl.k8s.io/release/${ver}/bin/linux/amd64/kubectl"
  $SUDO install -o root -g root -m 0755 "$tmp/kubectl" /usr/local/bin/kubectl
  rm -rf "$tmp"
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
  require_docker_access
  log "prerequisites ok: docker, kind, kubectl"
}

cluster_exists() { kind get clusters 2>/dev/null | grep -qx "$CLUSTER_NAME"; }

scenario_dir() {
  local n="${1:-}"
  [[ "$n" =~ ^[0-9]+$ ]] || die "scenario number required (1-5)"
  local prefix
  prefix="$(printf '%02d' "$((10#$n))")"
  local matches=("$SCRIPT_DIR"/scenarios/"$prefix"-*/)
  [ -d "${matches[0]}" ] || die "no scenario $prefix"
  printf '%s\n' "${matches[0]%/}"
}

scenario_namespace() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["namespace"])' "$1/expected.json"
}

kctl() { kubectl --context "kind-${CLUSTER_NAME}" "$@"; }

cmd_up() {
  cmd_prereqs
  if cluster_exists; then
    log "cluster ${CLUSTER_NAME} already exists"
  else
    kind create cluster --name "$CLUSTER_NAME" --config "$SCRIPT_DIR/kind-config.yaml"
  fi
  kind export kubeconfig --name "$CLUSTER_NAME"
  kctl wait --for=condition=Ready nodes --all --timeout=180s
}

cmd_down() {
  have kind || { log "kind is not installed, so there is no cluster ${CLUSTER_NAME} to delete; nothing to do"; return 0; }
  if cluster_exists; then kind delete cluster --name "$CLUSTER_NAME"; else log "cluster ${CLUSTER_NAME} not present; nothing to delete"; fi
}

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
  out="$(mktemp)"
  deadline=$((SECONDS + VERIFY_TIMEOUT))
  while true; do
    if "$KORB_BIN" diagnose --json --config "$KORB_CONFIG_PATH" --namespace "$ns" >"$out" \
        && check_findings "$expected" "$out"; then
      rm -f "$out"
      log "verify ok: $(basename "$dir") produced the expected rule"
      return 0
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      rm -f "$out"
      log "verify failed: expected rule not found within ${VERIFY_TIMEOUT}s"
      return 1
    fi
    sleep 5
  done
}

usage() {
  cat >&2 <<EOF
usage: $(basename "$0") prereqs | up | down | break <n> | reset <n> | verify <n>
EOF
  exit 64
}

main() {
  local sub="${1:-}"
  [ $# -gt 0 ] && shift
  case "$sub" in
    prereqs) cmd_prereqs ;;
    up) cmd_up ;;
    down) cmd_down ;;
    break) cmd_break "$@" ;;
    reset) cmd_reset "$@" ;;
    verify) cmd_verify "$@" ;;
    *) usage ;;
  esac
}

main "$@"
