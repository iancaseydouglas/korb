#!/usr/bin/env bash
# korb quick start driver.
#   quickstart.sh all | healthy | cilium | prereqs | venv | up | validate | health
#               | run-scenarios | scenarios | summary | scenario <n> | break <n> | revert <n>
#               | list-scenarios | down   [--cni kindnet|cilium] [--scenarios [all|1,4,5]] [--with-failures]
#
# A plain `all` brings the cluster up, runs the health gate, prints the summary and stops.
# Failure scenarios run only when opted in: --scenarios / --with-failures, or KORB_SCENARIOS.
# KORB_NO_INSTALL=1 reports missing prerequisites instead of installing them.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
BOOT="$SCRIPT_DIR/kind-bootstrap.sh"
VENV="${VENV:-$ROOT/.venv}"
PYTHON="${PYTHON:-python3}"
CONFIG="${KORB_CONFIG:-$ROOT/examples/korb.json}"
RUN_DIR="${KORB_RUN_DIR:-$ROOT/.korb/run}"
RESULTS="$RUN_DIR/results.tsv"
export KORB_BIN="${KORB_BIN:-$VENV/bin/korb}"
export KORB_CONFIG="$CONFIG"
CNI="${CNI:-kindnet}"
export CNI
SCEN_SPEC="${KORB_SCENARIOS:-}"

CURRENT_STEP="startup"
ACTIVE_SCENARIO=""
SELECTED=()
log() { printf '[quickstart] %s\n' "$*" >&2; }
step() { CURRENT_STEP="$1"; printf '\n==> %s\n' "$1" >&2; }

# ---- failure and signal handling ---------------------------------------------------------

# Revert the scenario that is currently applied (if any); safe to call more than once.
revert_active() {
  [ -n "$ACTIVE_SCENARIO" ] || return 0
  local n="$ACTIVE_SCENARIO"
  ACTIVE_SCENARIO=""
  log "reverting scenario $n before exiting"
  "$BOOT" reset "$n" || log "warning: could not revert scenario $n; run: make revert N=$n"
}
on_error() {
  local rc=$?
  revert_active || true
  printf '\n[quickstart] FAILED at step: %s (exit %s)\n' "$CURRENT_STEP" "$rc" >&2
  exit "$rc"
}
on_signal() {
  local name="$1" rc="$2"
  log "interrupted by $name during step: $CURRENT_STEP"
  revert_active || true
  exit "$rc"
}
trap on_error ERR
trap 'on_signal INT 130' INT
trap 'on_signal TERM 143' TERM
trap 'revert_active || true' EXIT

usage() {
  cat >&2 <<'EOF'
usage: quickstart.sh <command> [options]
commands:
  all              prereqs, venv, validate, cluster up, health gate, [scenarios if opted in], summary
  healthy          prereqs, venv, validate, cluster up, health gate, summary (stops there)
  cilium           same as healthy, with CNI=cilium
  prereqs | venv | validate | up | down
  health           re-run the health gate against the existing cluster
  scenarios        health gate, then every scenario (or --scenarios list), then summary
  run-scenarios    run the selected scenarios (needs a passed gate)
  summary          print the result table of the last run
  scenario <n>     gate, one full scenario cycle, gate again
  break <n>        gate, then apply scenario n and leave it broken
  revert <n>       undo scenario n and re-check health
  list-scenarios   print scenario directories in numeric order
options:
  --cni kindnet|cilium         network plugin (default kindnet; env CNI)
  --scenarios [all|1,4,5]      run these failure scenarios (no value = all; env KORB_SCENARIOS)
  --with-failures              same as --scenarios all
EOF
}

# usage_error CODE MESSAGE
usage_error() {
  local code="$1"; shift
  printf '[quickstart] error: %s\n' "$*" >&2
  usage
  exit "$code"
}

# ---- host prerequisites --------------------------------------------------------------------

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

# ---- results of the current run -------------------------------------------------------------
# One tab-separated line per outcome: key, result, health-after. The last line for a key wins.

record() { mkdir -p "$RUN_DIR"; printf '%s\t%s\t%s\n' "$1" "$2" "${3:--}" >>"$RESULTS"; }
results_reset() { mkdir -p "$RUN_DIR"; : >"$RESULTS"; }

LOOK_R=""; LOOK_H=""
lookup() {
  local key="$1" k r h
  LOOK_R=""; LOOK_H=""
  [ -f "$RESULTS" ] || return 1
  while IFS=$'\t' read -r k r h; do
    if [ "$k" = "$key" ]; then LOOK_R="$r"; LOOK_H="$h"; fi
  done <"$RESULTS"
  [ -n "$LOOK_R" ]
}

results_drop_scenarios() {
  local tmp="$RESULTS.tmp" k r h
  [ -f "$RESULTS" ] || return 0
  : >"$tmp"
  while IFS=$'\t' read -r k r h; do
    case "$k" in scenario:*) ;; *) printf '%s\t%s\t%s\n' "$k" "$r" "$h" >>"$tmp" ;; esac
  done <"$RESULTS"
  mv "$tmp" "$RESULTS"
}

# ---- scenario selection ----------------------------------------------------------------------

scenario_number() { local base="$1"; printf '%d' "$((10#${base%%-*}))"; }

# Fill SELECTED with scenario directory names for SPEC, ascending, without duplicates.
# SPEC is: empty or 0 (none), all, or a comma list of scenario numbers. Exits 2 on bad input.
resolve_selection() {
  local spec="${1//[[:space:]]/}" tok n name found avail
  local -a available=() nums=() toks=()
  SELECTED=()
  case "$spec" in "" | 0) return 0 ;; esac
  mapfile -t available < <("$BOOT" list-scenarios)
  [ "${#available[@]}" -gt 0 ] || usage_error 2 "no scenarios found under poc/scenarios"
  if [ "$spec" = "all" ]; then SELECTED=("${available[@]}"); return 0; fi
  avail=""
  for name in "${available[@]}"; do avail="$avail $(scenario_number "$name")"; done
  [[ "$spec" != *, ]] || usage_error 2 "invalid scenario list '${1}': trailing comma (use all, or a list such as 1,4,5)"
  IFS=',' read -r -a toks <<<"$spec"
  for tok in "${toks[@]}"; do
    [[ "$tok" =~ ^[0-9]+$ ]] \
      || usage_error 2 "invalid scenario '${tok}' in '${1}': use all, or a comma list of numbers such as 1,4,5 (available:${avail})"
    n=$((10#$tok))
    found=0
    for name in "${available[@]}"; do
      if [ "$(scenario_number "$name")" -eq "$n" ]; then found=1; fi
    done
    [ "$found" -eq 1 ] || usage_error 2 "scenario ${n} does not exist (available:${avail})"
    nums+=("$n")
  done
  while IFS= read -r n; do
    for name in "${available[@]}"; do
      if [ "$(scenario_number "$name")" -eq "$n" ]; then SELECTED+=("$name"); fi
    done
  done < <(printf '%s\n' "${nums[@]}" | sort -un)
}

is_selected() {
  local want="$1" s
  for s in ${SELECTED[@]+"${SELECTED[@]}"}; do [ "$s" = "$want" ] && return 0; done
  return 1
}

# ---- steps ---------------------------------------------------------------------------------------

cmd_prereqs() {
  local tools="docker, kind, kubectl"
  if [ "$CNI" = "cilium" ]; then tools="$tools, cilium-cli"; fi
  step "prerequisites (curl, sudo, python3 >= 3.11, venv, $tools)"
  check_host_tools
  "$BOOT" prereqs
  results_reset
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
  step "kind cluster (CNI: $CNI)"
  "$BOOT" up
}

cmd_validate() {
  step "korb validate"
  [ -x "$KORB_BIN" ] || { log "error: korb not installed; run 'make venv'"; return 1; }
  "$KORB_BIN" validate --config "$CONFIG"
}

# The health gate. Records HEALTH GATE PASS/FAIL; any previous scenario rows are dropped.
cmd_health() {
  local rc=0
  step "health gate: nodes + kube-system ready, baseline workload, korb diagnose finds 0 findings"
  "$BOOT" health || rc=$?
  results_drop_scenarios
  if [ "$rc" -eq 0 ]; then
    record gate PASS -
  else
    record gate FAIL -
    log "HEALTH GATE FAILED: no failure scenario was applied (no break.yaml touched the cluster)"
  fi
  return "$rc"
}

# One full cycle for scenario N: clean slate, apply, verify, revert, health re-check.
# Sets CYC_RESULT and CYC_HEALTH (PASS/FAIL). The scenario is reverted on every exit path.
CYC_RESULT="PASS"; CYC_HEALTH="PASS"
scenario_cycle() {
  local n="$1" name="$2"
  CYC_RESULT="PASS"; CYC_HEALTH="PASS"
  step "scenario $name: clean slate"
  if ! "$BOOT" reset "$n"; then CYC_RESULT="FAIL"; fi
  if [ "$CYC_RESULT" = "PASS" ]; then
    ACTIVE_SCENARIO="$n"
    step "scenario $name: apply break.yaml"
    if ! "$BOOT" break "$n"; then CYC_RESULT="FAIL"; fi
  fi
  if [ "$CYC_RESULT" = "PASS" ]; then
    step "scenario $name: wait for korb to diagnose it"
    if ! "$BOOT" verify "$n"; then CYC_RESULT="FAIL"; fi
  fi
  step "scenario $name: revert"
  if "$BOOT" reset "$n"; then ACTIVE_SCENARIO=""; else CYC_HEALTH="FAIL"; ACTIVE_SCENARIO=""; log "error: could not revert $name"; fi
  step "scenario $name: health re-check"
  if [ "$CYC_HEALTH" = "PASS" ] && ! "$BOOT" recheck; then CYC_HEALTH="FAIL"; fi
}

require_gate_passed() {
  lookup gate && [ "$LOOK_R" = "PASS" ] \
    || { log "error: refusing to apply any break.yaml: the health gate has not passed in this run (run 'make health')"; return 1; }
}

# Runs every selected scenario in order. Stops (leaving the rest NOT RUN) when a re-check fails.
cmd_run_scenarios() {
  local name n failed=0
  if [ "${#SELECTED[@]}" -eq 0 ]; then log "no scenarios selected; nothing to run"; return 0; fi
  require_gate_passed || return 1
  results_drop_scenarios
  for name in "${SELECTED[@]}"; do
    n="$(scenario_number "$name")"
    scenario_cycle "$n" "$name"
    record "scenario:$name" "$CYC_RESULT" "$CYC_HEALTH"
    if [ "$CYC_RESULT" != "PASS" ]; then failed=$((failed + 1)); fi
    if [ "$CYC_HEALTH" != "PASS" ]; then
      log "health re-check failed after $name: stopping; remaining scenarios are NOT RUN"
      return 1
    fi
  done
  [ "$failed" -eq 0 ]
}

cmd_summary() {
  local overall="PASS" name res ha avail=()
  mapfile -t avail < <("$BOOT" list-scenarios)
  printf '\n== korb quick start summary ==\n'
  printf 'CNI: %s\n\n' "$CNI"
  printf '%-30s %-14s %s\n' STEP RESULT HEALTH-AFTER
  if lookup gate; then res="$LOOK_R"; else res="NOT RUN"; fi
  printf '%-30s %-14s %s\n' "HEALTH GATE" "$res" "-"
  [ "$res" = "PASS" ] || overall="FAIL"
  for name in ${avail[@]+"${avail[@]}"}; do
    if is_selected "$name"; then
      if lookup "scenario:$name"; then res="$LOOK_R"; ha="$LOOK_H"; else res="NOT RUN"; ha="-"; fi
      { [ "$res" = "PASS" ] && [ "$ha" = "PASS" ]; } || overall="FAIL"
    else
      res="NOT SELECTED"; ha="-"
    fi
    printf '%-30s %-14s %s\n' "$name" "$res" "$ha"
  done
  if [ "${#SELECTED[@]}" -eq 0 ]; then
    printf '\nFailure scenarios were not run (none selected). To run them:\n'
    printf '  make quickstart SCENARIOS=all          # or SCENARIOS=1,4,5 (SCENARIOS=1 means only scenario 1)\n'
    printf '  poc/quickstart.sh all --scenarios all  # or --scenarios 1,4,5, or --with-failures\n'
    if [ "$overall" = "PASS" ]; then
      printf '\nThe cluster is healthy and no scenario is applied. To break one yourself and look around:\n'
      printf '  make break N=3     apply scenario 3 and leave it broken (then run: korb diagnose)\n'
      printf '  make revert N=3    undo it and re-check health\n'
    fi
  fi
  printf '\nOVERALL: %s\n' "$overall"
  [ "$overall" = "PASS" ]
}

cmd_all() {
  cmd_prereqs
  cmd_venv
  cmd_validate
  cmd_up
  local rc=0
  trap - ERR   # gate and scenario failures are recorded and summarised, not fatal mid-way
  cmd_health || rc=$?
  if [ "$rc" -eq 0 ] && [ "${#SELECTED[@]}" -gt 0 ]; then cmd_run_scenarios || rc=$?; fi
  cmd_summary || rc=$?
  return "$rc"
}

cmd_healthy() {
  cmd_prereqs
  cmd_venv
  cmd_validate
  cmd_up
  local rc=0
  trap - ERR
  cmd_health || rc=$?
  cmd_summary || rc=$?
  return "$rc"
}

# Gate, then every selected scenario (default: all), then the summary. Assumes the cluster is up.
cmd_scenarios() {
  local rc=0
  [ "${#SELECTED[@]}" -gt 0 ] || resolve_selection all
  trap - ERR
  cmd_health || rc=$?
  if [ "$rc" -eq 0 ]; then cmd_run_scenarios || rc=$?; fi
  cmd_summary || rc=$?
  return "$rc"
}

# Reads the scenario number argument; sets SC_N and SC_NAME or exits 2.
need_scenario() {
  local n="${1:-}" name
  [[ "$n" =~ ^[0-9]+$ ]] || { log "error: scenario number required, e.g. make scenario N=4"; exit 2; }
  SC_N=""; SC_NAME=""
  while IFS= read -r name; do
    if [ "$(scenario_number "$name")" -eq "$((10#$n))" ]; then SC_N="$((10#$n))"; SC_NAME="$name"; fi
  done < <("$BOOT" list-scenarios)
  [ -n "$SC_NAME" ] || { log "error: scenario $((10#$n)) does not exist (see: poc/quickstart.sh list-scenarios)"; exit 2; }
}

cmd_scenario() {
  local rc=0
  need_scenario "${1:-}"
  [ -x "$KORB_BIN" ] || { log "error: korb not installed; run 'make venv'"; return 1; }
  "$BOOT" prereqs
  trap - ERR
  SELECTED=("$SC_NAME")
  cmd_health || rc=$?
  if [ "$rc" -eq 0 ]; then
    scenario_cycle "$SC_N" "$SC_NAME"
    record "scenario:$SC_NAME" "$CYC_RESULT" "$CYC_HEALTH"
    { [ "$CYC_RESULT" = "PASS" ] && [ "$CYC_HEALTH" = "PASS" ]; } || rc=1
  fi
  cmd_summary || rc=$?
  if [ "$rc" -eq 0 ]; then log "scenario $SC_N: PASS"; else log "scenario $SC_N: FAIL"; fi
  return "$rc"
}

# Apply one scenario and leave it broken for manual poking. Refuses unless the gate passes.
cmd_break() {
  local rc=0
  need_scenario "${1:-}"
  [ -x "$KORB_BIN" ] || { log "error: korb not installed; run 'make venv'"; return 1; }
  trap - ERR
  cmd_health || rc=$?
  if [ "$rc" -ne 0 ]; then
    log "refusing to break scenario $SC_N: the cluster is not healthy (see the health gate output above)"
    return 1
  fi
  step "scenario $SC_NAME: apply break.yaml (left in place)"
  "$BOOT" reset "$SC_N" || return 1
  "$BOOT" break "$SC_N" || return 1
  if "$BOOT" verify "$SC_N"; then
    log "scenario $SC_N is applied and korb diagnosed it. Inspect it with: kubectl --context kind-korb-poc get pods -A, korb diagnose"
  else
    log "scenario $SC_N is applied but korb did not report the expected finding in time"
    log "undo it with: make revert N=$SC_N"
    return 1
  fi
  log "undo it with: make revert N=$SC_N"
}

cmd_revert() {
  need_scenario "${1:-}"
  trap - ERR
  step "scenario $SC_NAME: revert"
  "$BOOT" reset "$SC_N" || return 1
  step "scenario $SC_NAME: health re-check"
  if "$BOOT" recheck; then log "reverted scenario $SC_N; cluster healthy again"; else return 1; fi
}

cmd_down() { "$BOOT" down; }

# Run a step as its own command: on failure, print the summary table too.
with_summary_on_failure() {
  local rc=0
  trap - ERR
  "$@" || rc=$?
  if [ "$rc" -ne 0 ]; then cmd_summary || true; fi
  return "$rc"
}

main() {
  local sub="${1:-}" flag_scen=0 val
  local -a positional=()
  [ $# -gt 0 ] && shift
  while [ $# -gt 0 ]; do
    case "$1" in
      --scenarios)
        if [ $# -ge 2 ] && [[ "$2" != -* ]]; then SCEN_SPEC="$2"; shift 2; else SCEN_SPEC="all"; shift; fi
        flag_scen=1 ;;
      --scenarios=*)
        val="${1#*=}"
        [ -n "$val" ] || usage_error 64 "--scenarios= needs a value (all, or a list such as 1,4,5)"
        SCEN_SPEC="$val"; flag_scen=1; shift ;;
      --with-failures) SCEN_SPEC="all"; flag_scen=1; shift ;;
      --cni)
        { [ $# -ge 2 ] && [[ "$2" != -* ]]; } || usage_error 64 "--cni needs a value (kindnet or cilium)"
        CNI="$2"; shift 2 ;;
      --cni=*)
        val="${1#*=}"
        [ -n "$val" ] || usage_error 64 "--cni= needs a value (kindnet or cilium)"
        CNI="$val"; shift ;;
      -*) usage_error 64 "unknown option: $1" ;;
      *) positional+=("$1"); shift ;;
    esac
  done
  case "$CNI" in
    kindnet | cilium) ;;
    *) log "error: unsupported CNI '${CNI}': use CNI=kindnet (default) or CNI=cilium"; exit 2 ;;
  esac
  export CNI
  case "$sub" in
    all | health | scenarios | run-scenarios | summary) ;;
    *) [ "$flag_scen" -eq 0 ] || usage_error 64 "--scenarios/--with-failures only apply to: all, scenarios, run-scenarios" ;;
  esac
  case "$sub" in
    all | prereqs | health | scenarios | run-scenarios | summary) resolve_selection "$SCEN_SPEC" ;;
  esac
  case "$sub" in
    all) cmd_all ;;
    healthy) cmd_healthy ;;
    cilium) CNI="cilium"; export CNI; cmd_healthy ;;
    prereqs) cmd_prereqs ;;
    venv) cmd_venv ;;
    up) cmd_up ;;
    validate) cmd_validate ;;
    health) with_summary_on_failure cmd_health ;;
    run-scenarios) with_summary_on_failure cmd_run_scenarios ;;
    scenarios) cmd_scenarios ;;
    summary) cmd_summary ;;
    scenario) cmd_scenario ${positional[@]+"${positional[@]}"} ;;
    break) cmd_break ${positional[@]+"${positional[@]}"} ;;
    revert) cmd_revert ${positional[@]+"${positional[@]}"} ;;
    list-scenarios) "$BOOT" list-scenarios ;;
    down) cmd_down ;;
    *) usage; exit 64 ;;
  esac
}

main "$@"
