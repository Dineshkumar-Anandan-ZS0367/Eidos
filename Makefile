# Eidos - simple shortcuts.  Run `make` (or `make help`) to see everything.
#
# Typical first run:
#   make up            # start postgres, qdrant, docling
#   make setup         # install packages, create tables, load config
#   make register FILE=data/input/afcon_pack_p0001-0200.pdf
#   make toc           # Stage 1 (TOC) on the last registered document
#   make process       # everything
#   make ui            # open http://localhost:8501
#
# The last registered VERSION_ID is remembered in .last_version, so you don't have to copy it around.
# Pass VID=<id> to work on a different one.

SHELL := /bin/bash
.DEFAULT_GOAL := help

FILE   ?= data/input/afcon_pack_p0001-0200.pdf
VID    ?= $(shell cat .last_version 2>/dev/null)
PAGES  ?=
STAGES ?=
WORKERS ?= 8
Q      ?= What is the minimum pipe wall thickness?
OUT    ?= data/export/$(VID)
CYPHER ?=

# Docling Serve: local container by default; set EIDOS_DOCLING_URL (+ EIDOS_DOCLING_API_KEY) in .env to use
# Docling on another machine (see deploy/docling/README.md). `make up` then starts only PostgreSQL + Qdrant.
_env = $(shell grep -E '^$(1)=' .env 2>/dev/null | tail -1 | cut -d= -f2-)
DOCLING_URL ?= $(or $(EIDOS_DOCLING_URL),$(call _env,EIDOS_DOCLING_URL),http://localhost:5001)
DOCLING_KEY ?= $(or $(EIDOS_DOCLING_API_KEY),$(call _env,EIDOS_DOCLING_API_KEY))
DOCLING_LOCAL := $(if $(filter http://localhost% http://127.0.0.1%,$(DOCLING_URL)),yes,)
_dkey = $(if $(DOCLING_KEY),-H "X-Api-Key: $(DOCLING_KEY)",)
PARALLEL ?= 1
CHECK_PAGES ?= 6

STAGE1 := register_pages,render,triage,toc,toc_assign
EIDOS  := uv run eidos

_pages  = $(if $(PAGES),--pages $(PAGES),)
_stages = $(if $(STAGES),--stages $(STAGES),)

define need_vid
	@if [ -z "$(VID)" ]; then echo "No document yet: run 'make register FILE=...' first (or pass VID=...)"; exit 1; fi
endef

.PHONY: help up down health docling-check api web-install web-build web-dev setup install init migrate seed seed-force register toc process extract retry status \
        stages ui ask ask-llm export test lint logs clean-version

help: ## Show this help
	@echo "Eidos commands (current document: $(if $(VID),$(VID),none))"
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "Variables: FILE=<pdf>  VID=<version id>  PAGES=1-50  STAGES=toc,toc_assign  WORKERS=8  Q=\"question\""

# ---------------------------------------------------------------------------------------------- services
up: ## Start PostgreSQL, Qdrant (+ local Docling unless EIDOS_DOCLING_URL points elsewhere) and wait for Docling
	docker compose up -d postgres qdrant $(if $(DOCLING_LOCAL),docling,)
	@echo "Docling Serve: $(DOCLING_URL) $(if $(DOCLING_LOCAL),(local container),(remote machine))"
	@echo -n "Waiting for Docling Serve "; for i in $$(seq 1 60); do \
		curl -sf $(_dkey) $(DOCLING_URL)/health >/dev/null && { echo " ready"; exit 0; }; echo -n "."; sleep 3; done; \
		echo " not ready yet - $(if $(DOCLING_LOCAL),check 'make logs',check the GPU machine (deploy/docling/README.md))"

down: ## Stop the services (data is kept)
	docker compose stop

health: ## Check that the services respond
	@printf "PostgreSQL : "; docker exec eidos-postgres pg_isready -U eidos >/dev/null 2>&1 && echo ok || echo DOWN
	@printf "Qdrant     : "; curl -sf localhost:6333/readyz >/dev/null && echo ok || echo DOWN
	@printf "Docling    : "; curl -sf $(_dkey) $(DOCLING_URL)/health >/dev/null && echo "ok ($(DOCLING_URL))" || echo "DOWN ($(DOCLING_URL))"

logs: ## Follow Docling Serve logs (local container)
	@$(if $(DOCLING_LOCAL),docker logs -f --tail 100 eidos-docling,echo "Docling is remote ($(DOCLING_URL)): run 'docker compose logs -f' on that machine")

docling-check: ## Check Docling: version, API key, speed (PARALLEL=4); SHEET=1 compares standard vs Granite VLM accuracy
	$(EIDOS) docling-check --pages $(CHECK_PAGES) --parallel $(PARALLEL) $(if $(SHEET),--sheet,)

# ---------------------------------------------------------------------------------------------- setup
setup: install init ## First-time setup: install packages, create tables, load config

install: ## Install Python packages
	uv sync

init: ## Create tables and load configuration (safe to repeat)
	$(EIDOS) db-init
	$(EIDOS) seed

migrate: ## Upgrade an existing database (new tables/columns, graph view) - safe to repeat
	$(EIDOS) db-migrate

seed: ## Load new configuration from config/seed (keeps existing rows)
	$(EIDOS) seed

seed-force: ## Reload configuration from config/seed, overwriting edits made in Admin
	$(EIDOS) seed --overwrite

# ---------------------------------------------------------------------------------------------- processing
register: ## Register a PDF: make register FILE=path/to/file.pdf
	@test -f "$(FILE)" || { echo "File not found: $(FILE)"; exit 1; }
	@vid=$$($(EIDOS) register "$(FILE)" | tail -1); \
		echo "$$vid" > .last_version; echo "Registered: $$vid  (saved as current document)"

toc: ## Stage 1 only: pages + TOC (on the current document)
	$(call need_vid)
	$(EIDOS) process $(VID) --stages $(STAGE1) --workers $(WORKERS) $(_pages)

process: ## Run all stages (or STAGES=a,b  PAGES=1-50)
	$(call need_vid)
	$(EIDOS) process $(VID) --workers $(WORKERS) $(_stages) $(_pages)

extract: ## Stage 2 onwards (after 'make toc')
	$(call need_vid)
	$(EIDOS) process $(VID) --workers $(WORKERS) $(_pages) \
		--stages docling_extract,drawing_extract,toc_refine,vlm_diagrams,references,entities,toc_enrich,coverage,index,validate

retry: ## Redo stages/pages: make retry STAGES=triage PAGES=10-20
	$(call need_vid)
	$(EIDOS) process $(VID) --force --workers $(WORKERS) $(_stages) $(_pages)

status: ## Show stage-by-stage status of the current document
	$(call need_vid)
	$(EIDOS) status $(VID)

stages: ## List the processing stages in order
	$(EIDOS) stages

# ---------------------------------------------------------------------------------------------- web (Open WebUI fork)
api: ## Start the Eidos API + web app on http://localhost:8600 (serves frontend/build when built)
	$(EIDOS) api --port 8600

web-install: ## Install the frontend's npm packages (first time)
	cd frontend && npm install

web-dev: ## Frontend dev server with hot reload on http://localhost:5173 (needs 'make api' running)
	cd frontend && npm run dev

web-build: ## Build the frontend into frontend/build; 'make api' then serves it at http://localhost:8600
	cd frontend && npm run build

# ---------------------------------------------------------------------------------------------- explore
ui: ## Start the Streamlit app on http://localhost:8501 (classic screens)
	uv run streamlit run ui/app.py

ask: ## Ask without the LLM (evidence only): make ask Q="your question"
	$(call need_vid)
	$(EIDOS) ask "$(Q)" --version $(VID) --no-llm

ask-llm: ## Ask and let the LLM write a cited answer: make ask-llm Q="your question"
	$(call need_vid)
	$(EIDOS) ask "$(Q)" --version $(VID)

export: ## Export manifests, graph (nodes/edges), evidence, coverage and review queue: make export [OUT=dir] [CYPHER=1]
	$(call need_vid)
	$(EIDOS) export $(VID) --out $(OUT) $(if $(CYPHER),--cypher,)

# ---------------------------------------------------------------------------------------------- dev
test: ## Run the test suite (synthetic data only)
	uv run pytest -q

lint: ## Lint the code
	uv run ruff check src ui tests

clean-version: ## Forget the remembered current document (does not delete anything)
	rm -f .last_version
