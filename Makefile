# korb quick start. Logic lives in poc/quickstart.sh and poc/kind-bootstrap.sh.
#
#   make quickstart                    cluster + health gate, then stop (no failure scenarios)
#   make quickstart SCENARIOS=all      ... then also run the failure scenarios
#   make quickstart CNI=cilium         use Cilium instead of kindnet
# Run `make help` for every target.
QS := poc/quickstart.sh

# CNI=kindnet (default) or cilium. Anything else is rejected by the scripts (exit 2).
CNI ?= kindnet
# SCENARIOS: unset, empty or 0 = no failure scenarios; all; or a list such as 1,4,5.
# (A single number means that scenario: SCENARIOS=1 runs scenario 1 only. Use all for every one.)
SCEN := $(or $(SCENARIOS),$(KORB_SCENARIOS))
SCEN_ON = $(filter-out 0,$(strip $(SCEN)))
export CNI
export KORB_SCENARIOS = $(SCEN)
# Options passed to the script: the CNI, and the scenario selection when there is one.
QSC = --cni $(CNI)
QSS = $(QSC)$(if $(SCEN_ON), --scenarios $(SCEN))

.NOTPARALLEL:
.PHONY: quickstart prereqs venv validate up healthy health run-scenarios summary scenarios
.PHONY: scenario break revert cilium test down clean help

quickstart: prereqs venv validate up health $(if $(SCEN_ON),run-scenarios) summary

prereqs:
	@$(QS) prereqs $(QSC)

venv:
	@$(QS) venv

validate:
	@$(QS) validate

up:
	@$(QS) up $(QSC)

# healthy (and cilium) stop at a healthy cluster: any SCENARIOS setting is ignored here.
healthy: override SCEN :=
healthy: prereqs venv validate up health summary

health:
	@$(QS) health $(QSS)

run-scenarios:
	@$(QS) run-scenarios $(QSS)

summary:
	@$(QS) summary $(QSS)

# Explicit opt-in: the gate, then every scenario (or the SCENARIOS list), then the summary.
scenarios: override SCEN := $(if $(SCEN_ON),$(SCEN),all)
scenarios: health run-scenarios summary

# usage: make scenario N=4
scenario:
	@$(QS) scenario "$(N)" $(QSC)

# usage: make break N=3   (refuses unless the health gate passes; leaves the scenario applied)
break:
	@$(QS) break "$(N)" $(QSC)

# usage: make revert N=3
revert:
	@$(QS) revert "$(N)" $(QSC)

cilium: override CNI := cilium
cilium: healthy

test: venv
	@.venv/bin/pytest -q

down:
	@$(QS) down

clean:
	rm -rf .venv .korb examples/.korb

help:
	@echo "korb quick start (CNI=kindnet|cilium, SCENARIOS=all|1,4,5)"
	@echo "  quickstart     prereqs, venv, validate, cluster up, health gate, summary; scenarios only with SCENARIOS=..."
	@echo "  prereqs        check/install docker, kind, kubectl (and cilium-cli when CNI=cilium)"
	@echo "  venv           create .venv and install korb"
	@echo "  validate       korb validate"
	@echo "  up             create the cluster only (no health gate)"
	@echo "  healthy        up + health gate; stop here for a healthy cluster"
	@echo "  health         re-run the health gate on the existing cluster"
	@echo "  run-scenarios  run the scenarios selected by SCENARIOS (after the gate)"
	@echo "  summary        print the result table of the last run"
	@echo "  scenarios      health gate, then all scenarios (or the SCENARIOS list), then summary"
	@echo "  scenario N=n   gate, one full scenario cycle, gate again"
	@echo "  break N=n      gate, then apply scenario n and leave it broken"
	@echo "  revert N=n     undo scenario n and re-check health"
	@echo "  cilium         healthy cluster on Cilium + Hubble (CNI=cilium)"
	@echo "  test           run the test suite"
	@echo "  down           delete the cluster"
	@echo "  clean          remove .venv, .korb and examples/.korb"
