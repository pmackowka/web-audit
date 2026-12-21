.DEFAULT_GOAL := help
SHELL := /bin/bash
.PHONY: help setup test audit review rebuild open-report audit-open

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

review: ## Ocena audytora (claude -p) w najnowszym raporcie (opcjonalnie SLUG=...)
	@report=$$(ls -dt reports/????-??-??-$${SLUG:-*}/ 2>/dev/null | head -n 1); \
	test -n "$$report" || { echo 'Brak raportu w reports/'; exit 1; }; report=$${report%/}; \
	echo "Ocena audytora: $$report"; \
	claude -p "Przeczytaj CLAUDE.md. Raport już istnieje w $$report (nie uruchamiaj audit.py, nie używaj przeglądarki). Wykonaj kroki 3-5 procedury i zapisz ocenę w $$report/findings.json zgodnie ze schematem. Nic innego nie zapisuj." \
	  --permission-mode dontAsk --max-turns 80 \
	  --allowedTools "Read" "Glob" "Grep" "Edit(/$$report/findings.json)" </dev/null >/dev/null; \
	test -f "$$report/findings.json" || { echo 'Ocena audytora nie powstała'; exit 1; }; \
	$(MAKE) rebuild SLUG=$${report#reports/????-??-??-}

audit-open: audit review ## Audyt, ocena audytora i otwarcie raportu w Chrome
	@$(MAKE) open-report
