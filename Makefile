# Txori Kantua: common commands. Run `make` to list them.
#
# On the Raspberry Pi (from a checkout of this repository):
#   make install     install or update everything (asks for sudo)
#   make check       is everything working?
# On a laptop:
#   make dev && make test

SHELL := /bin/bash
PI_HOST ?= $(shell hostname).local
VENV ?= .venv
PYTHON ?= python3
SYSTEMD_UNITS := mosquitto txori-kantua txori-inference txori-sensors txori-ingest txori-api txori-health txori-species-media caddy grafana-server

.DEFAULT_GOAL := help
.PHONY: help install update check recovery status logs urls listen-on listen-off restart \
        dashboards-check hardware-test dev test test-all clean

help: ## list the commands
	@echo "Txori Kantua"
	@echo
	@echo "On the Raspberry Pi:"
	@grep -hE '^[a-z-]+:.*## pi:' $(MAKEFILE_LIST) | sed -E 's/:.*## pi:/\t/' | awk -F'\t' '{printf "  make %-17s %s\n", $$1, $$2}'
	@echo
	@echo "On a laptop (development):"
	@grep -hE '^[a-z-]+:.*## dev:' $(MAKEFILE_LIST) | sed -E 's/:.*## dev:/\t/' | awk -F'\t' '{printf "  make %-17s %s\n", $$1, $$2}'

# --- Raspberry Pi ---------------------------------------------------------------------

install: ## pi: install or update the whole station (idempotent; keeps data and passwords)
	sudo deploy/install_all.sh

update: ## pi: git pull and install again
	git pull --ff-only
	sudo deploy/install_all.sh

check: ## pi: services, web, API, Grafana and fresh data
	@sudo deploy/check_station.sh

recovery: ## pi: full post-reboot report of #29 (waits up to 5 min for a new event)
	sudo deploy/systemd/check_recovery.sh --wait 300

status: ## pi: systemd state of every unit
	@systemctl --no-pager list-units 'txori-*' mosquitto.service caddy.service grafana-server.service --all

logs: ## pi: follow the logs of every service (Ctrl+C to leave)
	sudo journalctl -f -o short $(addprefix -u ,$(SYSTEMD_UNITS))

urls: ## pi: links and demo credentials
	@echo "Public page: http://$(PI_HOST)/"
	@echo "Grafana:     http://$(PI_HOST):3000/   user: demo   password: txori-demo (read-only)"

listen-on: ## pi: start listening (same as pressing the button)
	sudo systemctl start txori-inference.service

listen-off: ## pi: stop listening
	sudo systemctl stop txori-inference.service

restart: ## pi: restart every station service
	sudo systemctl restart mosquitto txori-ingest txori-api txori-sensors txori-health txori-kantua txori-inference caddy grafana-server

dashboards-check: ## pi: run every Grafana panel against the live database
	@sudo env GRAFANA_USER=demo GRAFANA_PASSWORD=txori-demo \
	  python3 tools/check_dashboard.py --grafana http://127.0.0.1:3000 --db /var/lib/txori-kantua/events.sqlite

hardware-test: ## pi: hardware tests (microphone, I2C, GPIO, model, privacy); pauses listening meanwhile
	@was=$$(systemctl is-active txori-inference); \
	if [ "$$was" = active ]; then echo "pausing listening (the test needs the microphone)"; sudo systemctl stop txori-inference; fi; \
	cd /opt/txori-kantua/app && sudo -u txori /opt/txori-kantua/venv/bin/python -m pytest -q -p no:cacheprovider -m hardware tests/hardware; rc=$$?; \
	if [ "$$was" = active ]; then sudo systemctl start txori-inference; echo "listening resumed"; fi; \
	exit $$rc

# --- laptop ---------------------------------------------------------------------------

$(VENV)/bin/python:
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install --quiet --upgrade pip
	$(VENV)/bin/pip install --quiet -e '.[dev]'

dev: $(VENV)/bin/python ## dev: create .venv with the package and the test tools

test: $(VENV)/bin/python ## dev: tests that need no broker, model or hardware (as in CI)
	$(VENV)/bin/python -m pytest -q -m 'not hardware and not broker and not model'

test-all: $(VENV)/bin/python ## dev: also broker and model tests when available (skipped otherwise)
	$(VENV)/bin/python -m pytest -q -m 'not hardware'

clean: ## dev: remove the virtual environment and caches
	rm -rf $(VENV) .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
