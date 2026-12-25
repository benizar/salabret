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
.PHONY: models model compare-models calada-new
.PHONY: model-weights tarragona-mask-smoke
.PHONY: desktop-install desktop
.PHONY: install uninstall desktop-check desktop-stop deb
.PHONY: test-gui
.PHONY: review-pilot review-pilot-down
.PHONY: captures test-inference test-analysis test-export
CAPTURE_DIR ?= $(CURDIR)/sandbox/captures
OPENING_ONLY ?= 0
## Capture an isolated backend with headless Chromium. Optional PROJECT and WORKSPACE.
captures: build
	mkdir -p "$(CAPTURE_DIR)"
	$(DOCKER) build -t salabret-gui-tests-browser tests/browser
	@set -eu; srv=$$($(DOCKER) run -d --rm --tmpfs /app/sandbox --mount "type=bind,source=$(abspath $(DATA_ROOT)),target=/data,readonly" salabret-segmentation python -m salabret web serve --config salabret-web.yaml); \
	trap '$(DOCKER) rm -f "$$srv" >/dev/null' EXIT; \
	$(DOCKER) run --rm --user "$$(id -u):$$(id -g)" --shm-size=256m --network "container:$$srv" -e HOME=/tmp -e PROJECT="$(PROJECT)" -e WORKSPACE="$(WORKSPACE)" -e OPENING_ONLY="$(OPENING_ONLY)" -v "$(abspath $(CAPTURE_DIR)):/captures" -v "$(CURDIR)/tests/browser/captures.py:/opt/captures.py:ro" salabret-gui-tests-browser python3 /opt/captures.py

## Verify inference adapters and the project execution pipeline.
test-inference:
	$(MAKE) test-python PYTEST_PATHS='tests/pipeline/test_models.py tests/project/test_project_test.py'

## Verify analysis counts, lineage and review statistics.
test-analysis:
	$(MAKE) test-python PYTEST_PATHS=tests/salabret_web/test_analysis.py

## Verify reviewed products and portable project round trips.
test-export:
	$(MAKE) test-python PYTEST_PATHS='tests/salabret_review/test_api.py tests/project/test_transfer.py tests/salabret_web/test_app.py' PYTEST_ARGS='-q -k "export or transfer or transports"'
.PHONY: help-all map-sources acquisition-help require-acquisition

quote = '$(subst ','"'"',$(1))'
COMMAND ?=
SECTION ?=
COLOR ?= auto
HELP_ALL ?= 0
ACQUISITION_DIR ?= ../pantena
COMPOSE ?= docker compose
SERVICE ?= segmentation-cpu
TEST_SERVICE ?= checks
DOCKER ?= docker
NODE_IMAGE ?= node:20-alpine
PROJECT ?=
CALADA ?= inicial
CALADA_NAME ?= $(CALADA)
FROM_CALADA ?= inicial
DATA_ROOT ?= $(CURDIR)/res/data
export SALABRET_DATA_ROOT ?= $(DATA_ROOT)
export SALABRET_DATA_MOUNT ?= $(DATA_ROOT)
MODEL ?=
MODEL_CACHE ?= sandbox/models
OFFLINE ?= 0
MODELS ?=
ARCHIVE ?= dist/transfers/$(PROJECT).salabret.zip
EXPORTED_BY ?=
PACKAGE_MODE ?= reference
ESTIMATE_ONLY ?= 0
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
RUN_DIR ?= $(if $(strip $(PROJECT)),projects/$(PROJECT)/$(if $(strip $(TEST_RUN_ID)),sandbox/tests/$(TEST_RUN_ID),dist$(if $(filter-out inicial,$(CALADA)),/calades/$(CALADA))),dist)
REVIEW_WORKSPACE ?= $(RUN_DIR)/review.gpkg
PILOT_DIR ?=
PILOT_COMPOSE = SALABRET_PILOT_DIR="$(abspath $(PILOT_DIR))" $(COMPOSE) -p salabret-review-pilot -f compose.review-pilot.yaml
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

WEB_DATA_MOUNT ?= /data
WEB_COMPOSE = SALABRET_DATA_MOUNT="$(WEB_DATA_MOUNT)" SALABRET_PORT="$(PORT)" SALABRET_BIND_HOST="$(BIND_HOST)" \
	SALABRET_WEB_CONFIG="$(WEB_CONFIG)" SALABRET_CONTAINER_PORT="$(WEB_CONTAINER_PORT)" $(COMPOSE)
TEST_RUN_OPTIONS = $(if $(strip $(TEST_RUN_ID)),--run-id "$(TEST_RUN_ID)") \
	$(if $(filter 1,$(OVERWRITE)),--overwrite)
PROJECT_TEST_OPTIONS = $(TEST_RUN_OPTIONS) $(if $(strip $(COUNT)),--count "$(COUNT)") \
	$(if $(filter 1,$(PREPARE_ONLY)),--prepare-only)

##@ Getting started [start]
## Show the command reference without running tasks.
##: [SECTION=...] [COMMAND=...]
##> Usage: make; make help; make help SECTION=web; make help COMMAND=export.
##> Optional: COLOR=auto|always|never. Colors are automatic on a terminal; use COLOR=always when piping. NO_COLOR disables automatic colors.
help:
	@help_tty=0; if test -t 1; then help_tty=1; fi; \
	HELP_TTY="$$help_tty" HELP_COLOR=$(call quote,$(COLOR)) \
	HELP_COMMAND=$(call quote,$(COMMAND)) HELP_SECTION=$(call quote,$(SECTION)) \
	HELP_ALL=$(call quote,$(HELP_ALL)) \
	HELP_ORDER='start web projects portability models data review examples validation cleanup aliases' \
	HELP_TITLE='SALABRET' HELP_SUBTITLE='Seed-guided geospatial segmentation, project portability and review' \
	awk -v width="$${COLUMNS:-120}" -f scripts/make_help.awk $(MAKEFILE_LIST)

help-all: HELP_ALL=1
## Include advanced commands and compatibility aliases.
##: [SECTION=...]
##> Usage: make help-all; make help-all SECTION=validation.
help-all: help

##@ Build and web application [web]
## Install the Ubuntu applications-menu entry for this checkout.
desktop-install: native-window
	python3 scripts/desktop.py --install

## Install the per-user desktop launcher from this checkout.
install: desktop-install

## Remove the per-user launcher, retaining projects and runtime data.
uninstall:
	python3 scripts/desktop.py --uninstall

## Check Docker client, daemon access, Compose and Buildx.
desktop-check:
	python3 scripts/desktop.py --check

## Stop the desktop service.
desktop-stop:
	python3 scripts/desktop.py --stop

## Build the standalone Ubuntu desktop installer.
LOGO_MASTER := res/brand/salabret-dock.svg
LOGO_PNG := $(addprefix res/brand/generated/salabret-,$(addsuffix .png,32 48 64 128 256))
.PHONY: logos
## Generate all web, documentation and native logo assets from the sea-and-net SVG.
logos: res/brand/salabret.svg salabret_review/static/salabret.svg $(LOGO_PNG)

res/brand/salabret.svg salabret_review/static/salabret.svg: $(LOGO_MASTER)
	cp "$<" "$@"

res/brand/generated/salabret-%.png: $(LOGO_MASTER)
	mkdir -p "$(@D)"
	inkscape "$<" --export-width=$* --export-height=$* --export-filename="$@"

native-window: logos dist/native/salabret-window

dist/native/salabret-window: desktop/Dockerfile desktop/Cargo.toml desktop/build.rs desktop/tauri.conf.json desktop/src/main.rs res/brand/generated/salabret-128.png
	docker buildx build -f desktop/Dockerfile --output type=local,dest=dist/native .

.PHONY: native-window
.PHONY: dev dev-stop
DEV_WAYLAND_SOCKET ?= $(XDG_RUNTIME_DIR)/$(WAYLAND_DISPLAY)
DEV_STATE_DIR ?= $(HOME)/.cache/salabret/dev
DEV_COMPOSE = DEV_STATE_DIR=$(call quote,$(DEV_STATE_DIR)) DEV_WAYLAND_SOCKET=$(call quote,$(DEV_WAYLAND_SOCKET)) LOCAL_UID=$$(id -u) LOCAL_GID=$$(id -g) SALABRET_PORT=$(DEV_PORT) SALABRET_DATA_MOUNT=/data $(COMPOSE) -p salabret-dev -f docker-compose.yml -f compose.dev-window.yaml
DEV_PORT ?= 8011
DEV_COLOR_SCHEME ?= $(subst ',,$(shell gsettings get org.gnome.desktop.interface color-scheme 2>/dev/null))

## Open the current checkout in a containerized Tauri window (Ubuntu Wayland).
dev:
	@test -d $(call quote,$(DATA_ROOT)) || { printf '%s\n' 'No es troba la carpeta DATA_ROOT de Pantena.' >&2; exit 1; }
	@test -S $(call quote,$(DEV_WAYLAND_SOCKET)) || { printf '%s\n' 'Cal una sessió gràfica Wayland.' >&2; exit 1; }
	$(MAKE) native-window
	@mkdir -p $(call quote,$(DEV_STATE_DIR))
	SALABRET_COLOR_SCHEME=$(call quote,$(DEV_COLOR_SCHEME)) SALABRET_GTK_THEME=$(if $(filter prefer-dark,$(DEV_COLOR_SCHEME)),Adwaita:dark,Adwaita) $(DEV_COMPOSE) up --build --detach --force-recreate web window

## Stop the development window and its backend.
dev-stop:
	$(DEV_COMPOSE) down

deb: native-window
	python3 scripts/build_deb.py

## Open Salabret with a separate user projects directory.
desktop:
	python3 scripts/desktop.py

## Build the segmentation runtime.
##: [SERVICE=...]
##> Usage: make build [SERVICE=segmentation-cpu]. Use SERVICE=segmentation for the GPU runtime.
build:
	$(COMPOSE) build "$(SERVICE)"

## Run the web application in the foreground.
##: [PORT=8000]
##> Usage: make serve [PORT=8000] [WEB_CONFIG=salabret-web.yaml] [DATA_ROOT=/path/to/data]. Stop with Ctrl+C.
##> Notes: Run make build first. The web application only browses its configured storage.input_roots.
serve:
	$(WEB_COMPOSE) up --no-build "$(WEB_SERVICE)"

## Start the web application in the background.
##: [PORT=8000]
##> Usage: make up [PORT=8000] [WEB_CONFIG=salabret-web.yaml] [DATA_ROOT=/path/to/data].
##> Defaults: BIND_HOST=127.0.0.1; START_TIMEOUT=120. SERVICE=segmentation selects the GPU web service.
up:
	$(WEB_COMPOSE) up --detach --no-build --wait --wait-timeout "$(START_TIMEOUT)" "$(WEB_SERVICE)"
	@printf 'Salabret: http://%s:%s\n' "$(BIND_HOST)" "$(PORT)"

## Stop the web application and its GPU profile.
##> Usage: make down.
down:
	$(WEB_COMPOSE) --profile gpu down

##@ Compatibility aliases [aliases]
##! Alias for up.
##> Usage: make serve-up.
serve-up: up
##! Alias for down.
##> Usage: make serve-down.
serve-down: down

##@ Build and web application [web]
## Follow web application logs.
##: [LOG_ARGS=...]
##> Usage: make logs [LOG_ARGS="--tail=100"]. Default: --follow.
logs:
	$(WEB_COMPOSE) --profile gpu logs $(LOG_ARGS) web web-gpu

## Show web service and container status.
##> Usage: make status.
status:
	$(WEB_COMPOSE) --profile gpu ps --all

## Validate the resolved Compose configuration.
##: [WEB_CONFIG=...]
##> Usage: make check-config [PORT=8000] [WEB_CONFIG=salabret-web.yaml].
check-config:
	$(WEB_COMPOSE) --profile gpu config --quiet

##@ Development and validation [validation]
##! Run the advanced Salabret CLI.
##: ARGS="..."
##> Usage: make cli ARGS="--help".
cli:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret $(ARGS)

require-project:
	@test -n "$(strip $(PROJECT))" || { echo 'Set PROJECT=<slug>.' >&2; exit 2; }

require-crs:
	@test -n "$(strip $(CRS))" || { echo 'Set an explicit CRS with CRS=EPSG:25831.' >&2; exit 2; }

require-workspace:
	@test -f "$(REVIEW_WORKSPACE)" || { echo 'Review workspace not found: $(REVIEW_WORKSPACE). Set PROJECT, TEST_RUN_ID or REVIEW_WORKSPACE.' >&2; exit 2; }

##@ Projects and missions [projects]
## Create another production plan within the project, without copying imagery or results.
##: PROJECT=<slug> CALADA=<new-id> [CALADA_NAME=...] [FROM_CALADA=inicial]
calada-new: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project new-calada $(call quote,$(PROJECT)) $(call quote,$(CALADA)) --name $(call quote,$(CALADA_NAME)) --from-calada $(call quote,$(FROM_CALADA))

## List persistent projects.
##> Usage: make missions.
missions:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project list

## Create an editable project configuration.
##: PROJECT=<slug>
##> Usage: make mission-init PROJECT=my-project [IMAGERY_SOURCE=geotiff_collection].
##> Outputs: projects/<slug>/project.yaml. A mission uses the persistent project engine.
mission-init: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project init \
		"$(PROJECT)" --imagery-source "$(IMAGERY_SOURCE)"

## Run segmentation for a persistent project.
##: PROJECT=<slug> [CALADA=inicial]
##> Usage: make mission PROJECT=my-project [CALADA=inicial] [DATA_ROOT=/path/to/data].
##> Outputs: projects/<slug>/dist/ (initial) or dist/calades/<id>/ (named run).
mission: project
## Run a configured project test in its sandbox.
##: PROJECT=<slug>
##> Usage: make mission-test PROJECT=my-project [TEST_CONFIG=tests/smoke/test.yaml] [TEST_RUN_ID=my-test] [COUNT=5] [DEVICE=auto].
##> Optional: PREPARE_ONLY=1; OVERWRITE=1. Outputs: projects/<slug>/sandbox/tests/<run-id>/.
mission-test: project-test
## Serve a project or test review workspace.
##: PROJECT=<slug>
##> Usage: make mission-review PROJECT=my-project [TEST_RUN_ID=my-test] [PORT=8000].
##> Inputs: review.gpkg from the selected run; REVIEW_WORKSPACE can select an explicit file.
mission-review: review
## Export reviewed geometries from a project run.
##: PROJECT=<slug>
##> Usage: make mission-export PROJECT=my-project [TEST_RUN_ID=my-test] [COLLECTION=...].
##> Outputs: reviewed GeoJSON at DELIVERABLE; active review conflicts must be resolved.
mission-export: review-export

##@ Project portability [portability]
## Package project data, caches, results and review decisions.
##: PROJECT=<slug> [PACKAGE_MODE=reference|full|linked|area] [ESTIMATE_ONLY=1]
##> Usage: make export PROJECT=my-project [ARCHIVE=dist/transfers/my-project.salabret.zip]. Use DATA_ROOT=/path/to/disk for /data inputs.
##> Outputs: .salabret archive; ESTIMATE_ONLY=1 reports the uncompressed budget without writing it. Reference and linked archives require the named input roots at restore.
export: project-export
## Restore a portable project archive.
##: ARCHIVE=<path.zip>
##> Usage: make import ARCHIVE=dist/transfers/my-project.salabret.zip.
##> Inputs: an existing Salabret project archive. Paths and managed project outputs are validated.
import: project-import

##@ Compatibility aliases [aliases]
##! Alias for export.
##: PROJECT=<slug>
##> Usage: make project-export PROJECT=my-project.
project-export: require-project
	SALABRET_DATA_MOUNT=/data $(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project export \
		"$(PROJECT)" --output "$(ARCHIVE)" --mode $(call quote,$(PACKAGE_MODE)) --web-config "$(WEB_CONFIG)" $(if $(filter 1,$(ESTIMATE_ONLY)),--estimate) $(if $(strip $(EXPORTED_BY)),--exported-by $(call quote,$(EXPORTED_BY)))

##! Alias for import.
##: ARCHIVE=<path.zip>
##> Usage: make project-import ARCHIVE=project.salabret.zip.
project-import:
	@test -f "$(ARCHIVE)" || { echo 'Set ARCHIVE=path.zip to an existing project archive.' >&2; exit 2; }
	SALABRET_DATA_MOUNT=/data $(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project import "$(ARCHIVE)" --web-config "$(WEB_CONFIG)"

##@ Model catalog [models]
## List configured models, provenance and availability.
##> Usage: make models. Model definitions contain weights, download information and metadata.
models:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret models list

## Inspect locally cached model weights and verify declared digests, without downloading.
##: [MODEL_CACHE=<path>]
##> Defaults: sandbox/models. Only declared checkpoint bytes in the selected cache are inspected.
model-weights:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret models weights --cache-dir $(call quote,$(MODEL_CACHE)) --verify

## Show one model definition and resource requirements.
##: MODEL=<id>
##> Usage: make model MODEL=model-id.
model:
	@test -n "$(strip $(MODEL))" || { echo 'Set MODEL=<id>.' >&2; exit 2; }
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret models show "$(MODEL)"

## Compare configured model variants on a project.
##: PROJECT=<slug> MODELS="..."
##> Usage: make compare-models PROJECT=my-project MODELS="model-a model-b" [COUNT=5] [DEVICE=auto] [RUN_ID=full].
compare-models: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project compare-models \
		"$(PROJECT)" $(foreach model,$(MODELS),--model "$(model)") \
		$(if $(strip $(COUNT)),--count "$(COUNT)") --device "$(DEVICE)" --run-id "$(RUN_ID)"

##@ Compatibility aliases [aliases]
##! Run the project engine directly; alias used by mission.
##: PROJECT=<slug>
##> Usage: make project PROJECT=my-project.
project: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project run "$(PROJECT)" --calada $(call quote,$(CALADA))

##! Run the project test engine; alias used by mission-test.
##: PROJECT=<slug>
##> Usage: make project-test PROJECT=my-project [TEST_CONFIG=tests/smoke/test.yaml].
project-test: require-project
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret project test \
		"$(PROJECT)" --test-config "$(TEST_CONFIG)" --device "$(DEVICE)" $(PROJECT_TEST_OPTIONS)

require-vila-seca:
	@case "$(SAMPLES)" in 5|25) ;; *) echo 'SAMPLES must be 5 or 25.' >&2; exit 2;; esac

##@ Reproducible examples [examples]
## Produce native SolarSeg masks for three fixed seeds on the local Tarragona VRT.
##: DATA_ROOT=<Pantena disk> [DEVICE=cpu|cuda] [SERVICE=segmentation] [OFFLINE=1]
##> Outputs: sandbox/repository-tests/tarragona-mask-smoke/ or TEST_RUN_ID. Requires downloaded imagery. OFFLINE=1 uses cached HF weights.
tarragona-mask-smoke:
	@mkdir -p sandbox/models sandbox/repository-tests
	SALABRET_DATA_MOUNT=/data $(COMPOSE) $(if $(filter 1,$(OFFLINE)),-f docker-compose.yml -f compose.offline.yaml) run --rm --no-deps $(if $(filter 1,$(OFFLINE)),-e HF_HUB_OFFLINE=1) "$(SERVICE)" \
		python -m salabret test run tests/repository/tarragona-mask-smoke/test.yaml --require-masks --device $(call quote,$(DEVICE)) $(TEST_RUN_OPTIONS)

## Run the explicit Vila-seca project test.
##: [SAMPLES=5|25]
##> Usage: make vila-seca-test SAMPLES=5. Requires the configured Tarragona project and example inputs.
vila-seca-test: require-vila-seca
	$(MAKE) mission-test PROJECT=tarragona TEST_CONFIG=tests/vila-seca-$(SAMPLES)/test.yaml

## Review the selected Vila-seca example run.
##: [SAMPLES=5|25]
##> Usage: make vila-seca-review SAMPLES=5 [TEST_RUN_ID=...].
vila-seca-review: require-vila-seca
	$(MAKE) mission-review PROJECT=tarragona TEST_RUN_ID="$(if $(strip $(TEST_RUN_ID)),$(TEST_RUN_ID),vila-seca-$(SAMPLES))"

## Export reviewed geometries from the Vila-seca example.
##: [SAMPLES=5|25]
##> Usage: make vila-seca-export SAMPLES=5 [TEST_RUN_ID=...].
vila-seca-export: require-vila-seca
	$(MAKE) mission-export PROJECT=tarragona TEST_RUN_ID="$(if $(strip $(TEST_RUN_ID)),$(TEST_RUN_ID),vila-seca-$(SAMPLES))"

##@ Development and validation [validation]
## Run the model-backed, single-seed repository smoke test.
##: [DEVICE=auto]
##> Usage: make repository-smoke [TEST_RUN_ID=...] [OVERWRITE=1].
##> Inputs: tests/repository/single-location/test.yaml by default.
repository-smoke:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret test run \
		"$(REPOSITORY_SMOKE_TEST_CONFIG)" --device "$(DEVICE)" $(TEST_RUN_OPTIONS)

## Run the canonical 50-seed repository test.
##: [DEVICE=auto]
##> Usage: make repository-test [REPOSITORY_TEST_CONFIG=tests/repository/fifty-random/test.yaml] [TEST_RUN_ID=...].
repository-test:
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret test run \
		"$(REPOSITORY_TEST_CONFIG)" --device "$(DEVICE)" $(TEST_RUN_OPTIONS)

## Serve an existing repository test review workspace.
##: [REPOSITORY_TEST_RUN_ID]
##> Usage: make repository-review [REPOSITORY_TEST_RUN_ID=fifty-random].
repository-review:
	$(MAKE) review REVIEW_WORKSPACE="$(REPOSITORY_TEST_DIR)/review.gpkg"

## Run the Python and frontend code checks.
##: [PYTEST_PATHS=...]
##> Usage: make test [PYTEST_PATHS=tests/pipeline/test_vrt.py] [PYTEST_ARGS="-q"]. Uses the checks runtime and frontend test images.
test: test-python test-frontend

## Exercise first-visit workflows in a real browser inside disposable containers.
test-gui: build
	@mkdir -p "$(CAPTURE_DIR)/calada"
	@set -e; export LOCAL_UID=$$(id -u) LOCAL_GID=$$(id -g) CALADA_CAPTURES="$(abspath $(CAPTURE_DIR))/calada"; trap '$(COMPOSE) -p salabret-gui-tests -f tests/browser/compose.yaml down' EXIT; \
	$(COMPOSE) -p salabret-gui-tests -f tests/browser/compose.yaml up --build --abort-on-container-exit --exit-code-from browser

##! Run only the Python test suite.
##: [PYTEST_PATHS=...]
##> Usage: make test-python [PYTEST_PATHS=tests/pipeline/test_vrt.py].
test-python:
	$(COMPOSE) run --rm --no-deps "$(TEST_SERVICE)" python -m pytest $(PYTEST_PATHS) $(PYTEST_ARGS)

##! Run the frontend logic tests.
##> Usage: make test-frontend.
test-frontend:
	$(DOCKER) run --rm -v "$(CURDIR):/app:ro" -w /app $(NODE_IMAGE) node --test tests/salabret_web/frontend/panels.test.mjs tests/salabret_review/frontend/evidence.test.mjs
	$(DOCKER) run --rm -v "$(CURDIR):/app:ro" -w /app $(NODE_IMAGE) node \
		tests/salabret_web/frontend/segment_logic.test.js
	$(DOCKER) run --rm -v "$(CURDIR):/app:ro" -w /app $(NODE_IMAGE) node \
		tests/salabret_review/frontend/review_logic.test.js

##! Run the opt-in pipeline performance checks.
##: [SERVICE=...]
##> Usage: make benchmark. Enables SALABRET_RUN_PERFORMANCE=1 for this invocation.
benchmark:
	$(COMPOSE) run --rm --no-deps -e SALABRET_RUN_PERFORMANCE=1 "$(SERVICE)" \
		python -m pytest -q -s tests/pipeline/test_performance.py

##@ Masks and independent review [review]
## Consolidate external masks in an explicit target CRS.
##: CRS=EPSG:... INPUTS="..."
##> Usage: make consolidate PROJECT=my-project INPUTS="input.geojson" CRS=EPSG:25831.
##> Outputs: CONSOLIDATED_DIR; the reusable mask engine does not require the segmentation pipeline.
consolidate: require-crs
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret masks consolidate \
		$(INPUTS) --target-crs "$(CRS)" --output-dir "$(CONSOLIDATED_DIR)"

## Import an existing run into an independent review workspace.
##: PROJECT=<slug> CRS=EPSG:...
##> Usage: make review-init PROJECT=my-project CRS=EPSG:25831 [RUN_ID=full] [WMS_URL=...] [WMS_LAYER=...].
##> Outputs: IMPORTED_REVIEW_WORKSPACE.
review-init: require-project require-crs
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret review init \
		--workspace "$(IMPORTED_REVIEW_WORKSPACE)" --input "$(RUN_DIR)/review.gpkg" \
		--working-crs "$(CRS)" $(if $(strip $(WMS_URL)),--wms-url "$(WMS_URL)") \
		$(if $(strip $(WMS_LAYER)),--wms-layer "$(WMS_LAYER)")

## Serve an existing self-contained review GeoPackage.
##: REVIEW_WORKSPACE=<path>
##> Usage: make review REVIEW_WORKSPACE=path/to/review.gpkg [PORT=8000]. PROJECT and TEST_RUN_ID can select the default workspace.
review: require-workspace
	$(COMPOSE) run --rm --no-deps -p "$(BIND_HOST):$(PORT):$(PORT)" "$(SERVICE)" \
		python -m salabret review serve --workspace "$(REVIEW_WORKSPACE)" \
		--host 0.0.0.0 --port "$(PORT)"

## Start the isolated review pilot on a private Unix socket for Tailscale Serve.
##: PILOT_DIR=<private directory with review.gpkg and access.yaml>
review-pilot: build
	@test -n "$(PILOT_DIR)" && test -f "$(PILOT_DIR)/review.gpkg" && test -f "$(PILOT_DIR)/access.yaml"
	$(PILOT_COMPOSE) up --detach --wait --wait-timeout "$(START_TIMEOUT)"

## Stop the isolated review pilot.
review-pilot-down:
	$(PILOT_COMPOSE) down

## Export reviewed geometries from an existing workspace.
##: REVIEW_WORKSPACE=<path>
##> Usage: make review-export REVIEW_WORKSPACE=path/to/review.gpkg [DELIVERABLE=output.geojson] [COLLECTION=...].
review-export: require-workspace
	$(COMPOSE) run --rm --no-deps "$(SERVICE)" python -m salabret review export \
		--workspace "$(REVIEW_WORKSPACE)" --output "$(DELIVERABLE)" --reviewed-only \
		$(if $(strip $(COLLECTION)),--collection-id "$(COLLECTION)") $(if $(strip $(EXPORTED_BY)),--exported-by $(call quote,$(EXPORTED_BY)))

require-acquisition:
	@test -f $(call quote,$(ACQUISITION_DIR)/Makefile) || { printf 'Acquisition checkout not found: %s. Clone git@github.com:benizar/pantena.git next to Salabret or set ACQUISITION_DIR=/path/to/checkout.\n' $(call quote,$(ACQUISITION_DIR)) >&2; exit 2; }

##@ Pantena datasets [data]
## Show the provider, product and access tree from Salabret.
##: [PROVIDER=...] [PRODUCT=...]
##> Usage: make map-sources [PROVIDER=ign] [PRODUCT=pnoa-anual] [ACCESS=wms] [YEAR=2024] [FORMAT=tree|json].
##> Defaults: ACQUISITION_DIR=../pantena. Set ACQUISITION_DIR=/path/to/checkout for a separate repository.
##> Notes: Delegates to the independent Pantena checkout. Reads its local catalog without Docker, network access or downloads.
map-sources: require-acquisition
	@$(MAKE) --no-print-directory -C $(call quote,$(ACQUISITION_DIR)) map-sources

## Open the independent Pantena command reference.
##: [COMMAND=...] [SECTION=...]
##> Usage: make acquisition-help [COMMAND=download] [SECTION=downloads] [COLOR=always].
##> Defaults: ACQUISITION_DIR=../pantena. The checkout must already exist.
acquisition-help: require-acquisition
	@$(MAKE) --no-print-directory -C $(call quote,$(ACQUISITION_DIR)) help

##@ Generated files and cleanup [cleanup]
## Remove Python caches and project test sandboxes.
##> Usage: make clean. Deletes caches, temporary files and projects/*/sandbox; persistent project data is retained.
clean: clean-python clean-project

##! Remove Python caches, test coverage and temporary logs.
##> Usage: make clean-python.
clean-python:
	@rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov \
		logs tmp temp __pycache__
	@find salabret_pipeline salabret_masks salabret_review salabret_web modules \
		scripts tests -type d -name __pycache__ -prune -exec rm -rf {} +

##! Delete every project test sandbox.
##> Usage: make clean-project. Deletes projects/*/sandbox.
clean-project:
	@rm -rf projects/*/sandbox

##! Delete generated masks under dist/masks.
##> Usage: make clean-outputs.
clean-outputs:
	@rm -rf dist/masks/*

##! Delete downloaded models under sandbox/models.
##> Usage: make clean-models. Weights must be downloaded again before reuse.
clean-models:
	@rm -rf sandbox/models

##! Remove caches, test sandboxes, mask outputs and downloaded models.
##> Usage: make clean-all. Combines clean, clean-outputs and clean-models.
clean-all: clean clean-outputs clean-models
