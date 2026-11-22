# AGENTS.md - Guia per treballar amb IA en aquest projecte

## Visio del projecte

Salabret aplica models de segmentacio guiats per llavors geoespacials i permet
consolidar, revisar i exportar mascares. La fotovoltaica es el cas d'us actual,
no el limit del producte. Els punts son llavors, no veritat terreny. Altres
geometries llavor i generadors per a altres classes requereixen adaptadors.

## Operacio

- Fer servir `make` per construir, servir, aturar, provar i operar missions.
- Docker i el CLI son detalls interns dels objectius Make. Per a ordres
  avancades usar `make cli ARGS="..."`; no donar ordres Docker directes com
  a flux habitual a l'usuari.
- Una missio correspon a un projecte persistent; no introdueix un altre motor.
- Els objectius generics no han d'assumir classe, model, proveidor ni territori.
- Els casos de Vila-seca i Tarragona son exemples explicits i reproduibles.

## Estructura clau

- `projects/` - Configuracio, tests i dades lleugeres persistents per projecte
- `salabret_pipeline/` - Preparacio, deteccio, segmentacio i runs
- `salabret_masks/` - Ingestio i consolidacio global reutilitzable
- `salabret_review/` - Revisio Leaflet/FastAPI en GeoPackage versionable
- `modules/` - Moduls historics de processament independent
- `res/` - Recursos compartits del repositori
- `sandbox/` - Tests del repositori, treball temporal i models descarregats
- `dist/` - Outputs de workflows externs o modulars
- `config.yaml` - Configuracio global dels moduls historics

## Convencions de codi

### Python

- Estil PEP 8
- Type hints obligatoris
- Docstrings per a totes les funcions publiques
- Utilitzar `pathlib.Path` per a rutes
- CLI amb `click`

### Configuracio

- La pipeline persistent es configura a `projects/<slug>/project.yaml`
- Els tests es configuren a `projects/<slug>/tests/<test>/test.yaml`
- Els tests integrals del repositori es configuren a `tests/repository/`
- Tot ha de ser configurable via YAML o arguments CLI
- Mai hardcodejar rutes
- Rutes gestionades relatives al directori del projecte
- Inputs externs explicits poden ser absoluts o `repository://...`
- Outputs gestionats no poden escapar del directori del projecte
- `imagery.source` selecciona una sola font; mai hi ha fallback implicit
- Models, checkpoints, procedencia i recursos es declaren en un YAML per model
  sota `modules/<model>/config.yaml`; la web i el CLI descobreixen el registre.
- El codi registra adaptadors d'arquitectura, no inventaris de models o classes.
- Els candidats `planned` no es presenten com a executables. No inventar mesures
  de precisio o recursos ni interpretar les llavors com a referencia d'avaluacio.

### Execucio

- Projecte i test han de construir el mateix `RunSpec`
- Projecte i test han d'executar `run_project()`
- Les comparacions de models han de construir variants amb el mateix `RunSpec`
  i motor canonic; pesos, prompts i overrides queden registrats.
- La consolidacio de `salabret_masks` no ha de dependre de la pipeline
- La revisio de `salabret_review` ha de poder importar resultats externs

### Outputs

- `masks.geojson`: parts individuals amb lineage
- `proposal_masks.geojson`: propostes natives acceptades i rebutjades
- `installations.geojson`: candidats deduplicats globalment
- `context.geojson`: entorn espacial neutral amb atributs i lineage
- `review.gpkg`: punts, caixes, mascares i metadades completes del run
- `run.yaml`: metadades d'execucio, fonts i parametres
- Resultat real unic: `projects/<slug>/dist/`
- Tests de projecte: `projects/<slug>/sandbox/tests/<run-id>/`
- Tests de repositori: `sandbox/repository-tests/<run-id>/`
- Els rasters sota `projects/*/data/orthophotos/` no es versionen
- L'explorador web nomes pot navegar `storage.input_roots`; mai rutes arbitraries

## Comandes utils

```bash
# Web i missions
make build
make up
make status
make logs
make down
make missions
make mission PROJECT=<slug>
make mission-test PROJECT=<slug>

# Proves petites, revisio independent i exportacio
make vila-seca-test SAMPLES=5
make vila-seca-review SAMPLES=5
make vila-seca-export SAMPLES=5
make mission-export PROJECT=<slug>

# Trasllat complet i models
make export PROJECT=<slug>
make import ARCHIVE=dist/transfers/<slug>.salabret.zip
make models
make model MODEL=<model>
make compare-models PROJECT=<slug> MODELS="model-a model-b" COUNT=5

# Consolidar mascares externes
make consolidate PROJECT=<slug> INPUTS=input.geojson CRS=EPSG:25831

# Servir la revisio autocontinguda d'un run
make review REVIEW_WORKSPACE=dist/full/review.gpkg

# Suite rapida dins Docker
make test
```

## Errors comuns

1. **Ruta no trobada**: verificar-la respecte de l'arrel del projecte
2. **Cobertura insuficient**: revisar la font seleccionada explicitament
3. **Memoria insuficient**: reduir la seleccio del run o del test
4. **Export bloquejat**: resoldre solapaments actius a la revisio

## Quan modifies codi

1. Mantenir la compatibilitat amb inputs/outputs existents quan siga necessaria
2. Afegir tests per a funcions noves
3. Actualitzar docstrings i documentacio operativa
4. Verificar el CLI i la suite rapida dins Docker

## Arxius importants

- `projects/` - Projectes locals creats per l'usuari; el repositori comença buit
- `tests/repository/fifty-random/test.yaml` - Test integral canonic
- `salabret_pipeline/project.py` - Layout i resolucio de configuracio
- `salabret_pipeline/project_test.py` - Motor canonic de projecte i test
- `salabret_masks/` - Consolidacio neutral
- `salabret_review/` - Servei i interficie de revisio
- `scripts/cli.py` - CLI principal
