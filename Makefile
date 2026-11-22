.DEFAULT_GOAL := help
.PHONY: help project project-test repository-smoke repository-test test test-python test-frontend consolidate review-init review \
	repository-review \
	review-export clean clean-python clean-project clean-outputs clean-models \
	clean-all
.PHONY: build serve up down serve-up serve-down logs status check-config cli \
	mission-init missions mission mission-test mission-review mission-export \
	vila-seca-test vila-seca-review vila-seca-export require-vila-seca \
	require-project require-crs require-workspace benchmark
.PHONY: project-export project-import export import
.PHONY: models model compare-models

COMPOSE ?= docker compose
SERVICE ?= segmentation-cpu
TEST_SERVICE ?= checks
DOCKER ?= docker
NODE_IMAGE ?= node:20-alpine
PROJECT ?=
MODEL ?=
MODELS ?=
ARCHIVE ?= dist/transfers/$(PROJECT).salabret.zip
IMAGERY_SOURCE ?= geotiff_collection
TEST_CONFIG ?= tests/smoke/test.yaml
TEST_RUN_ID ?=
COUNT ?=
SAMPLES ?= 5
PREPARE_ONLY ?= 0
OVERWRITE ?= 0
REPOSITORY_TEST_CONFIG ?= tests/repository/fifty-random/test.yaml
REPOSITORY_SMOKE_TEST_CONFIG ?= tests/repository/single-location/test.yaml
REPOSITORY_TEST_RUN_ID ?= fifty-random
RUN_ID ?= full
DEVICE ?= auto
CRS ?=
PORT ?= 8000
BIND_HOST ?= 127.0.0.1
WEB_CONFIG ?= salabret-web.yaml
WEB_CONTAINER_PORT ?= 8000
WEB_SERVICE ?= $(if $(filter segmentation,$(SERVICE)),web-gpu,web)
START_TIMEOUT ?= 120
RUN_DIR ?= $(if $(strip $(PROJECT)),projects/$(PROJECT)/$(if $(strip $(TEST_RUN_ID)),sandbox/tests/$(TEST_RUN_ID),dist),dist)
REVIEW_WORKSPACE ?= $(RUN_DIR)/review.gpkg
COLLECTION ?=
IMPORTED_REVIEW_WORKSPACE ?= projects/$(PROJECT)/dist/reviews/$(RUN_ID).gpkg
DELIVERABLE ?= $(RUN_DIR)/deliverables/reviewed$(if $(strip $(COLLECTION)),-$(COLLECTION)).geojson
REPOSITORY_TEST_DIR ?= sandbox/repository-tests/$(REPOSITORY_TEST_RUN_ID)
INPUTS ?= $(RUN_DIR)/masks.geojson
CONSOLIDATED_DIR ?= $(RUN_DIR)/consolidated
WMS_URL ?=
WMS_LAYER ?=
ARGS ?= --help
LOG_ARGS ?= --follow
PYTEST_PATHS ?=
PYTEST_ARGS ?= -m 'not integration and not performance' -q

WEB_COMPOSE = SALABRET_PORT="$(PORT)" SALABRET_BIND_HOST="$(BIND_HOST)" \
	SALABRET_WEB_CONFIG="$(WEB_CONFIG)" SALABRET_CONTAINER_PORT="$(WEB_CONTAINER_PORT)" $(COMPOSE)
TEST_RUN_OPTIONS = $(if $(strip $(TEST_RUN_ID)),--run-id "$(TEST_RUN_ID)") \
	$(if $(filter 1,$(OVERWRITE)),--overwrite)
PROJECT_TEST_OPTIONS = $(TEST_RUN_OPTIONS) $(if $(strip $(COUNT)),--count "$(COUNT)") \
	$(if $(filter 1,$(PREPARE_ONLY)),--prepare-only)

help:
	@printf '%s\n' \
		'make build                         Construir l’entorn' \
		'make up / down                     Arrancar en segon pla / aturar la web' \
		'make serve                         Arrancar en primer pla (Ctrl+C per aturar)' \
		'make status / logs                 Estat / logs de la web' \
		'make missions                      Llistar missions (projectes)' \
		'make mission-init PROJECT=nom      Crear una configuració editable' \
		'make mission PROJECT=nom           Generar les màscares del projecte' \
		'make mission-test PROJECT=nom      Executar una prova en sandbox' \
		'make mission-review PROJECT=nom    Servir un paquet de revisió independent' \
		'make mission-export PROJECT=nom    Exportar només geometries revisades' \
		'make export PROJECT=nom            Empaquetar projecte, dades, cachés i decisions' \
		'make import ARCHIVE=ruta.zip       Restaurar un projecte complet' \
		'make models                       Catàleg, procedència i estat dels models' \
		'make model MODEL=nom               Fitxa de pesos, descàrrega i recursos' \
		'make compare-models PROJECT=nom MODELS="..." Comparar variants configurades' \
		'make vila-seca-test SAMPLES=5       Prova municipal reproduïble (5 o 25)' \
		'make vila-seca-review SAMPLES=5     Revisar eixa prova (web independent)' \
		'make vila-seca-export SAMPLES=5     Exportar eixa prova revisada' \
		'make test                          Proves de codi Python i frontend' \
		'make repository-smoke              Prova integral d’una llavor, amb models' \
		'make repository-test               Prova integral de 50 llavors' \
		'make cli ARGS="..."                 Accés al CLI per a operacions avançades' \
		'SERVICE=segmentation activa GPU; PORT canvia el port local de la web.' \
		'TEST_RUN_ID selecciona el resultat de prova per a revisió i exportació.'

build:
	$(COMPOSE) build "$(SERVICE)"

serve:
	$(WEB_COMPOSE) up --no-build "$(WEB_SERVICE)"

up:
	$(WEB_COMPOSE) up --detach --no-build --wait --wait-timeout "$(START_TIMEOUT)" "$(WEB_SERVICE)"
	@printf 'Salabret: http://%s:%s\n' "$(BIND_HOST)" "$(PORT)"

down:
	$(WEB_COMPOSE) --profile gpu down

serve-up: up
serve-down: down

logs:
	$(WEB_COMPOSE) --profile gpu logs $(LOG_ARGS) web web-gpu

status:
	$(WEB_COMPOSE) --profile gpu ps --all

check-config:
	$(WEB_COMPOSE) --profile gpu config --quiet

cli:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret $(ARGS)

require-project:
	@test -n "$(strip $(PROJECT))" || { echo 'Cal indicar PROJECT=nom.' >&2; exit 2; }

require-crs:
	@test -n "$(strip $(CRS))" || { echo 'Cal indicar un CRS explícit amb CRS=EPSG:…' >&2; exit 2; }

require-workspace:
	@test -f "$(REVIEW_WORKSPACE)" || { echo 'No existeix $(REVIEW_WORKSPACE). Indica PROJECT, TEST_RUN_ID o REVIEW_WORKSPACE.' >&2; exit 2; }

missions:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project list

mission-init: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project init \
		"$(PROJECT)" --imagery-source "$(IMAGERY_SOURCE)"

mission: project
mission-test: project-test
mission-review: review
mission-export: review-export

export: project-export
import: project-import

project-export: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project export \
		"$(PROJECT)" --output "$(ARCHIVE)"

project-import:
	@test -f "$(ARCHIVE)" || { echo 'Indica ARCHIVE=ruta.zip amb un paquet existent.' >&2; exit 2; }
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project import "$(ARCHIVE)"

models:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret models list

model:
	@test -n "$(strip $(MODEL))" || { echo 'Cal indicar MODEL=nom.' >&2; exit 2; }
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret models show "$(MODEL)"

compare-models: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project compare-models \
		"$(PROJECT)" $(foreach model,$(MODELS),--model "$(model)") \
		$(if $(strip $(COUNT)),--count "$(COUNT)") --device "$(DEVICE)" --run-id "$(RUN_ID)"

project: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project run "$(PROJECT)"

project-test: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project test \
		"$(PROJECT)" --test-config "$(TEST_CONFIG)" --device "$(DEVICE)" $(PROJECT_TEST_OPTIONS)

require-vila-seca:
	@case "$(SAMPLES)" in 5|25) ;; *) echo 'SAMPLES ha de ser 5 o 25.' >&2; exit 2;; esac

vila-seca-test: require-vila-seca
	$(MAKE) mission-test PROJECT=tarragona TEST_CONFIG=tests/vila-seca-$(SAMPLES)/test.yaml

vila-seca-review: require-vila-seca
	$(MAKE) mission-review PROJECT=tarragona TEST_RUN_ID="$(if $(strip $(TEST_RUN_ID)),$(TEST_RUN_ID),vila-seca-$(SAMPLES))"

vila-seca-export: require-vila-seca
	$(MAKE) mission-export PROJECT=tarragona TEST_RUN_ID="$(if $(strip $(TEST_RUN_ID)),$(TEST_RUN_ID),vila-seca-$(SAMPLES))"

repository-smoke:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret test run \
		"$(REPOSITORY_SMOKE_TEST_CONFIG)" --device "$(DEVICE)" $(TEST_RUN_OPTIONS)

repository-test:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret test run \
		"$(REPOSITORY_TEST_CONFIG)" --device "$(DEVICE)" $(TEST_RUN_OPTIONS)

repository-review:
	$(MAKE) review REVIEW_WORKSPACE="$(REPOSITORY_TEST_DIR)/review.gpkg"

test: test-python test-frontend

test-python:
	$(COMPOSE) run --rm --no-deps "$(TEST_SERVICE)" python -m pytest $(PYTEST_PATHS) $(PYTEST_ARGS)

test-frontend:
	$(DOCKER) run --rm -v "$(CURDIR):/app:ro" -w /app $(NODE_IMAGE) node \
		tests/salabret_web/frontend/segment_logic.test.js
	$(DOCKER) run --rm -v "$(CURDIR):/app:ro" -w /app $(NODE_IMAGE) node \
		tests/salabret_review/frontend/review_logic.test.js

benchmark:
	$(COMPOSE) run --rm --no-deps -e SALABRET_RUN_PERFORMANCE=1 "$(SERVICE)" \
		python -m pytest -q -s tests/pipeline/test_performance.py

consolidate: require-crs
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret masks consolidate \
		$(INPUTS) --target-crs "$(CRS)" --output-dir "$(CONSOLIDATED_DIR)"

review-init: require-project require-crs
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret review init \
		--workspace "$(IMPORTED_REVIEW_WORKSPACE)" --input "$(RUN_DIR)/review.gpkg" \
		--working-crs "$(CRS)" $(if $(strip $(WMS_URL)),--wms-url "$(WMS_URL)") \
		$(if $(strip $(WMS_LAYER)),--wms-layer "$(WMS_LAYER)")

review: require-workspace
	$(COMPOSE) run --rm --no-deps -p "$(BIND_HOST):$(PORT):$(PORT)" "$(SERVICE)" \
		python -m salabret review serve --workspace "$(REVIEW_WORKSPACE)" \
		--host 0.0.0.0 --port "$(PORT)"

review-export: require-workspace
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret review export \
		--workspace "$(REVIEW_WORKSPACE)" --output "$(DELIVERABLE)" --reviewed-only \
		$(if $(strip $(COLLECTION)),--collection-id "$(COLLECTION)")

clean: clean-python clean-project

clean-python:
	@rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov \
		logs tmp temp __pycache__
	@find salabret_pipeline salabret_masks salabret_review salabret_web modules \
		scripts tests -type d -name __pycache__ -prune -exec rm -rf {} +

clean-project:
	@rm -rf projects/*/sandbox

clean-outputs:
	@rm -rf dist/masks/*

clean-models:
	@rm -rf sandbox/models

clean-all: clean clean-outputs clean-models
