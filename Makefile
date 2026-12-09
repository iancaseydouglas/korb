# korb quick start. Logic lives in poc/quickstart.sh and poc/kind-bootstrap.sh.
QS := poc/quickstart.sh

.PHONY: quickstart prereqs venv up validate test scenario down clean

quickstart:
	@$(QS) all

prereqs:
	@$(QS) prereqs

venv:
	@$(QS) venv

up:
	@$(QS) up

validate:
	@$(QS) validate

test: venv
	@.venv/bin/pytest -q

# usage: make scenario N=4
scenario:
	@$(QS) scenario "$(N)"

down:
	@$(QS) down

clean:
	rm -rf .venv .korb examples/.korb
