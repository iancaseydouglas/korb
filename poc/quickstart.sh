#!/usr/bin/env bash
# korb quick start driver.
#   quickstart.sh all | prereqs | venv | up | validate | scenario <n> | down
# KORB_NO_INSTALL=1 reports missing prerequisites instead of installing them.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
BOOT="$SCRIPT_DIR/kind-bootstrap.sh"
VENV="$ROOT/.venv"
PYTHON="${PYTHON:-python3}"
CONFIG="${KORB_CONFIG:-$ROOT/examples/korb.json}"
export KORB_BIN="${KORB_BIN:-$VENV/bin/korb}"
export KORB_CONFIG="$CONFIG"

CURRENT_STEP="startup"
log() { printf '[quickstart] %s\n' "$*" >&2; }
step() { CURRENT_STEP="$1"; printf '\n==> %s\n' "$1" >&2; }
on_error() {
  local rc=$?
  printf '\n[quickstart] FAILED at step: %s (exit %s)\n' "$CURRENT_STEP" "$rc" >&2
  exit "$rc"
}
trap on_error ERR

# install hint for a package, by the package manager present on this host
pkg_hint() {
  local apt_pkg="$1" dnf_pkg="${2:-$1}"
  if command -v apt-get >/dev/null 2>&1; then printf 'sudo apt-get install -y %s' "$apt_pkg"
  elif command -v dnf >/dev/null 2>&1; then printf 'sudo dnf install -y %s' "$dnf_pkg"
  else printf 'install %s with your package manager' "$apt_pkg"; fi
}

# Host tools needed before anything else; reports every problem with its exact install hint.
check_host_tools() {
  local bad=0
  command -v curl >/dev/null 2>&1 \
    || { log "error: curl is missing. Install it: $(pkg_hint curl)"; bad=1; }
  if [ "$(id -u)" -ne 0 ] && ! command -v sudo >/dev/null 2>&1; then
    log "error: sudo is missing (needed to install docker/kind/kubectl). Install it as root: $(pkg_hint sudo)"
    bad=1
  fi
  if ! command -v "$PYTHON" >/dev/null 2>&1; then
    log "error: $PYTHON is missing. Install it: $(pkg_hint python3)"; bad=1
  elif ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    log "error: Python 3.11+ is required but $PYTHON is $("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo unknown)."
    log "       Install a newer one (e.g. $(pkg_hint python3.11 python3.11)) and re-run with PYTHON=/path/to/python3.x"
    bad=1
  elif ! "$PYTHON" -c 'import venv, ensurepip' 2>/dev/null; then
    log "error: python3-venv is not available for $PYTHON. Install it: $(pkg_hint python3-venv python3)"; bad=1
  fi
  [ "$bad" -eq 0 ] || return 1
  log "host tools ok: curl, sudo, python3 >= 3.11 with venv"
}

cmd_prereqs() {
  step "prerequisites (curl, sudo, python3 >= 3.11, venv, docker, kind, kubectl)"
  check_host_tools
  "$BOOT" prereqs
}

cmd_venv() {
  step "python venv and korb install"
  "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || { log "error: Python 3.11+ is required (set PYTHON=/path/to/python3.x)"; return 1; }
  if [ ! -x "$VENV/bin/python" ]; then
    "$PYTHON" -m venv "$VENV"
  else
    log "reusing existing venv at $VENV"
  fi
  "$VENV/bin/pip" install --quiet -e "${ROOT}[dev]"
  [ -x "$KORB_BIN" ] || { log "error: $KORB_BIN missing after install"; return 1; }
  log "korb installed at $KORB_BIN"
}

cmd_up() {
  step "kind cluster"
  "$BOOT" up
}

cmd_validate() {
  step "korb validate"
  [ -x "$KORB_BIN" ] || { log "error: korb not installed; run 'make venv'"; return 1; }
  "$KORB_BIN" validate --config "$CONFIG"
}

# break -> wait/diagnose/check -> reset for one scenario; returns non-zero on mismatch.
run_scenario() {
  local n="$1" rc=0
  step "scenario $n: reset, break, diagnose"
  "$BOOT" reset "$n"
  "$BOOT" break "$n"
  "$BOOT" verify "$n" || rc=$?
  step "scenario $n: reset"
  "$BOOT" reset "$n"
  return "$rc"
}

cmd_scenario() {
  local n="${1:-}"
  [[ "$n" =~ ^[0-9]+$ ]] || { log "error: scenario number required, e.g. make scenario N=4"; return 2; }
  [ -x "$KORB_BIN" ] || { log "error: korb not installed; run 'make venv'"; return 1; }
  "$BOOT" prereqs
  trap - ERR
  if run_scenario "$n"; then log "scenario $n: PASS"; else log "scenario $n: FAIL"; return 1; fi
}

cmd_all() {
  cmd_prereqs
  cmd_venv
  cmd_up
  cmd_validate
  local n label failed=0
  local -a rows=()
  trap - ERR   # scenario failures are recorded, not fatal
  for n in 1 2 3 4 5; do
    label="$(basename "$(printf '%s' "$ROOT"/poc/scenarios/"$(printf '%02d' "$n")"-*)")"
    if run_scenario "$n"; then
      rows+=("$(printf '%-3s %-24s %s' "$n" "$label" PASS)")
    else
      rows+=("$(printf '%-3s %-24s %s' "$n" "$label" FAIL)")
      failed=$((failed + 1))
    fi
  done
  printf '\n%-3s %-24s %s\n' '#' SCENARIO RESULT
  printf '%s\n' "${rows[@]}"
  if [ "$failed" -eq 0 ]; then
    printf '\nOVERALL: PASS (5/5)\n'
  else
    printf '\nOVERALL: FAIL (%d of 5 failed)\n' "$failed"
    return 1
  fi
}

cmd_down() { "$BOOT" down; }

main() {
  local sub="${1:-}"
  [ $# -gt 0 ] && shift
  case "$sub" in
    all) cmd_all ;;
    prereqs) cmd_prereqs ;;
    venv) cmd_venv ;;
    up) cmd_up ;;
    validate) cmd_validate ;;
    scenario) cmd_scenario "$@" ;;
    down) cmd_down ;;
    *) echo "usage: $(basename "$0") all | prereqs | venv | up | validate | scenario <n> | down" >&2; exit 64 ;;
  esac
}

main "$@"
