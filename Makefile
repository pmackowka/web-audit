.DEFAULT_GOAL := help
SHELL := /bin/bash
.PHONY: help setup test audit har rebuild open-report audit-open

export URL SLUG EXTRA

help: ## Lista dostępnych komend
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  %-16s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Środowisko .venv, zależności i Chromium
	uv sync
	uv run playwright install chromium

test: ## Testy parserów, bezpieczeństwa i renderera
	uv run python -m unittest

audit: ## Audyt (URL=... [SLUG=...] [EXTRA="url url"])
	@test -n "$$URL" || { echo 'Podaj URL'; exit 2; }
	@read -r -a urls <<< "$$EXTRA"; args=(); \
	for url in "$${urls[@]}"; do args+=(--extra-url "$$url"); done; \
	if [[ -n "$$SLUG" ]]; then args+=(--slug "$$SLUG"); fi; \
	uv run audit.py "$$URL" "$${args[@]}"

har: ## Samo HAR i CSV żądań jednej strony, bez klikania (URL=... [SLUG=...])
	@test -n "$$URL" || { echo 'Podaj URL'; exit 2; }
	@args=(); if [[ -n "$$SLUG" ]]; then args+=(--slug "$$SLUG"); fi; \
	uv run har.py "$$URL" "$${args[@]}"

rebuild: ## Odbudowa raportu z raw/ (SLUG=... [URL=...])
	@test -n "$$SLUG" || { echo 'Podaj SLUG'; exit 2; }
	@args=(); if [[ -n "$$URL" ]]; then args+=("$$URL"); fi; \
	uv run audit.py "$${args[@]}" --slug "$$SLUG" --rebuild

open-report: ## Otwiera najnowszy raport w Chrome (opcjonalnie SLUG=...)
	@shopt -s nullglob; \
	if [[ -n "$$SLUG" ]]; then files=(reports/????-??-??-"$$SLUG"/report.html); \
	else files=(reports/????-??-??-*/report.html); fi; \
	if (( $${#files[@]} == 0 )); then echo 'Brak raportu HTML w reports/'; exit 1; fi; \
	report=$$(ls -t "$${files[@]}" | head -n 1); \
	echo "Otwieram $$report"; open -a 'Google Chrome' "$$report"

audit-open: audit ## Audyt i otwarcie jego raportu w Chrome
	@$(MAKE) open-report
