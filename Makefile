.PHONY: help project project-test repository-smoke repository-test test test-python test-frontend consolidate review-init review \
	repository-review \
	review-export clean clean-python clean-project clean-outputs clean-models \
	clean-all

COMPOSE ?= docker compose
SERVICE ?= segmentation-cpu
DOCKER ?= docker
NODE_IMAGE ?= node:20-alpine
PROJECT ?=
TEST_CONFIG ?= tests/smoke/test.yaml
REPOSITORY_TEST_CONFIG ?= tests/repository/fifty-random/test.yaml
REPOSITORY_SMOKE_TEST_CONFIG ?= tests/repository/single-location/test.yaml
REPOSITORY_TEST_RUN_ID ?= fifty-random
RUN_ID ?= full
DEVICE ?= auto
CRS ?= EPSG:25831
PORT ?= 8000
RUN_DIR ?= projects/$(PROJECT)/dist
REVIEW_WORKSPACE ?= $(RUN_DIR)/review.gpkg
IMPORTED_REVIEW_WORKSPACE ?= projects/$(PROJECT)/dist/reviews/$(RUN_ID).gpkg
DELIVERABLE ?= projects/$(PROJECT)/dist/deliverables/$(RUN_ID).geojson
REPOSITORY_TEST_DIR ?= sandbox/repository-tests/$(REPOSITORY_TEST_RUN_ID)
INPUTS ?= $(RUN_DIR)/masks.geojson
CONSOLIDATED_DIR ?= $(RUN_DIR)/consolidated
WMS_URL ?= https://geoserveis.icgc.cat/servei/catalunya/orto-territorial/wms
WMS_LAYER ?= ortofoto_25cm_color_2024

help:
	@printf '%s\n' \
		'make project         Run the configured persistent project' \
		'make project-test    Run a project test through the same engine' \
		'make repository-smoke Run the fixed one-location repository smoke test' \
		'make repository-test Run the full 50-point repository test' \
		'make repository-review Serve its sequential mask reviewer' \
		'make test            Run the Python and frontend suites in Docker' \
		'make test-frontend   Run pure frontend behavior tests in Docker' \
		'make consolidate     Consolidate INPUTS into global installations' \
		'make review-init     Copy run evidence into a review GeoPackage' \
		'make review          Serve the Leaflet reviewer on PORT' \
		'make review-export   Export reviewed geometry to DELIVERABLE' \
		'make clean           Remove Python and project runtime caches'

project:
	$(COMPOSE) run --rm $(SERVICE) python -m salabret project run \
		$(PROJECT)

project-test:
	$(COMPOSE) run --rm $(SERVICE) python -m salabret project test \
		$(PROJECT) --test-config $(TEST_CONFIG) --device $(DEVICE)

repository-smoke:
	$(COMPOSE) run --rm $(SERVICE) python -m salabret test run \
		$(REPOSITORY_SMOKE_TEST_CONFIG) --device $(DEVICE)

repository-test:
	$(COMPOSE) run --rm $(SERVICE) python -m salabret test run \
		$(REPOSITORY_TEST_CONFIG) --device $(DEVICE)

repository-review:
	$(COMPOSE) run --rm -p $(PORT):$(PORT) $(SERVICE) \
		python -m salabret review serve \
		--workspace $(REPOSITORY_TEST_DIR)/review.gpkg \
		--host 0.0.0.0 --port $(PORT)

test: test-python test-frontend

test-python:
	$(COMPOSE) run --rm $(SERVICE) python -m pytest \
		-m 'not integration and not performance' -q

test-frontend:
	$(DOCKER) run --rm -v "$(CURDIR):/app:ro" -w /app $(NODE_IMAGE) node \
		tests/salabret_web/frontend/segment_logic.test.js
	$(DOCKER) run --rm -v "$(CURDIR):/app:ro" -w /app $(NODE_IMAGE) node \
		tests/salabret_review/frontend/review_logic.test.js

consolidate:
	$(COMPOSE) run --rm $(SERVICE) python -m salabret masks consolidate \
		$(INPUTS) --target-crs $(CRS) --output-dir $(CONSOLIDATED_DIR)

review-init:
	$(COMPOSE) run --rm $(SERVICE) python -m salabret review init \
		--workspace $(IMPORTED_REVIEW_WORKSPACE) --input $(RUN_DIR)/review.gpkg \
		--working-crs $(CRS) --wms-url $(WMS_URL) --wms-layer $(WMS_LAYER)

review:
	$(COMPOSE) run --rm -p $(PORT):$(PORT) $(SERVICE) \
		python -m salabret review serve --workspace $(REVIEW_WORKSPACE) \
		--host 0.0.0.0 --port $(PORT)

review-export:
	$(COMPOSE) run --rm $(SERVICE) python -m salabret review export \
		--workspace $(REVIEW_WORKSPACE) --output $(DELIVERABLE) --reviewed-only

clean: clean-python clean-project

clean-python:
	@rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov \
		logs tmp temp __pycache__
	@find salabret_pipeline salabret_masks salabret_review modules \
		scripts tests -type d -name __pycache__ -prune -exec rm -rf {} +

clean-project:
	@rm -rf projects/*/sandbox

clean-outputs:
	@rm -rf dist/masks/*

clean-models:
	@rm -rf sandbox/models

clean-all: clean clean-outputs clean-models
