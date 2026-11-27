# Salabret

<img src="res/brand/salabret.svg" alt="Salabret logo" width="176" align="right">

Segmentació geoespacial guiada per llavors: aplicar models sobre ortofoto,
consolidar les màscares i revisar-les abans d'exportar-les. La implementació
actual treballa amb punts de cerca i models fotovoltaics; ampliar-la a altres
geometries llavor i classes continua sent treball pendent. Els punts centren
la cerca, no són etiquetes ni geometries de veritat terreny.

Aquest repositori cobreix només el tram tècnic `llavor -> màscara -> revisió`.
El context de treball inclou l'estudi dels models d'implantació d'energies
renovables a Tarragona i territoris comparables. El repositori és actualment
al compte personal `benizar` de GitHub. La
separació d'abast i els criteris del nom estan documentats
a [`NAMING.md`](NAMING.md).

## Make command reference

`make` and `make help` show the English command reference with workflow sections,
aligned columns and terminal highlighting. Use `make help COMMAND=export` for
arguments and examples, `make help SECTION=projects` to filter, or `make help-all`
for advanced tasks. Set `COLOR=always` to force highlighting or `COLOR=never`
for plain output.

`make map-sources` delegates to [Pantena](https://github.com/benizar/pantena),
the independent dataset preparation tool. Clone it next to Salabret (`../pantena`).
`make acquisition-help COMMAND=download` opens that tool's help.
Set `ACQUISITION_DIR=/path/to/checkout` to use a separate repository.
See the [Make help guide](docs/make-help.md) for both command references.

## La metàfora del salabre

Un salabre serveix per pescar. En Salabret, les **llavors són l'esquer**:
pistes geomètriques que indiquen on val la pena buscar un objecte, sense donar
per fet que hi siga ni definir-ne el contorn. La **xarxa és el conjunt de
chips** que cobreix un context amb els perfils físics de cada model. Fer una
calada és explorar aquest context, proposar objectes, segmentar-los i revisar
què s'ha recollit.

La forma i l'extensió de la cerca es poden adaptar a l'estructura del paisatge.
Les parcel·les formen part del guiatge geomètric: agrupen llavors d'una mateixa
unitat i ajuden a construir-ne el context complet, amb un marge configurable.
Actualment els models reben retalls rectangulars que cobreixen aquesta extensió;
el límit parcel·lari no es passa automàticament al model com una màscara exacta.
Els polígons contextuals no equivalen al polígon de l'objecte que busquem.

El cas actual són els panells solars sobre ortofoto. El propòsit és treballar
amb objectes com arbres, aparcaments de bicicletes o altres classes sobre
ortofotos o imatges de satèl·lit georeferenciades preparades per als adaptadors.
Canviar d'objecte requereix pesos especialitzats adequats o prompts de text
adequats per als models de vocabulari obert, i validar-los amb imatges de
resolució i domini comparables. Les llavors continuen sent pistes, no veritat
terreny. Les noves geometries llavor i les entrades multiespectrals necessiten
els seus adaptadors o una preparació explícita.

Pantena prepara l’espai de treball amb imatges i geometries; Salabret hi busca
i segmenta els objectes. Les [icones de família](docs/branding.md) comparteixen
una malla, un cercle d'aigua i un peix recognoscible; el recinte de Pantena és
hexagonal i es veu en perspectiva.
Els puntets de menjar fan visible la metàfora de les llavors com a esquer.

## Arquitectura

[Pantena](https://github.com/benizar/pantena) prepara els originals en un
repositori independent; Salabret consumeix
els VRT i GeoPackages preparats. El contracte d'entrada, els noms de les
geometries i la política WMS/dades locals es descriuen a
[`docs/downloaded-data.md`](docs/downloaded-data.md).

```text
projects/<projecte>/
├── project.yaml              # configuració completa i defaults del projecte
├── data/
│   ├── seeds/                # fonts pròpies del projecte
│   └── orthophotos/          # rasters locals, no versionats
├── tests/<test>/test.yaml    # selecció reduïda + overrides
├── sandbox/                  # cache i outputs temporals dels tests del projecte
└── dist/                     # resultat únic, galeria i review.gpkg del projecte

sandbox/repository-tests/     # outputs dels tests integrals del repositori
tests/repository/             # configuració versionada d'aquests tests
```

Un **projecte**, un **test de projecte** i un **test de repositori** produeixen
el mateix `RunSpec` i executen exactament `run_project()`. Els tests només
canvien selecció, configuració i destinació; no mantenen una pipeline paral·lela.

Els inputs admeten rutes relatives al projecte, rutes absolutes externes o
`repository://...`. Els outputs gestionats no poden escapar del directori del
projecte.

### Rols dels models

Els models tenen contractes diferents i la GUI els presenta en blocs separats:

- **Proposta i segmentació**: SolarSeg genera candidats específics FV i màscares
  natives. SAM2 només resol candidats acceptats sense màscara nativa.
- **Detecció i evidència zero-shot**: OWLv2, GroundingDINO o YOLO-World
  s'executen sobre retalls centrats en les propostes. Comparen senyals FV i
  confusors habituals per aportar evidència contrastiva sobre cada proposta
  especialitzada; mai generen prompts ni màscares amb SAM2. Tots hereten el
  mateix vocabulari general del projecte.

Cada `modules/<model>/config.yaml` és la fitxa del model: declara el registre,
l'adaptador d'inferència, procedència, pesos i revisió, descàrrega, capacitats,
preprocessament i recursos. El catàleg descobreix aquests YAML; Python i la web
no mantenen una llista de checkpoints. Un model nou que reutilitza un adaptador
existent s'afegeix amb una fitxa; una arquitectura nova necessita també codi
d'adaptació i proves. Els projectes nous no assumeixen una classe ni seleccionen
cap generador de propostes. El vocabulari fotovoltaic antic només es conserva
com a compatibilitat explícita en un YAML de defaults.

**SolarSeg** és el nom local dels pesos
[`finloop/yolov8s-seg-solar-panels`](https://huggingface.co/finloop/yolov8s-seg-solar-panels),
un YOLOv8s-seg de tercers. No és un model entrenat pel projecte. La fitxa
inclou autor, dataset publicat, revisió seleccionada i fitxer `best.pt`.
El registre complet i el protocol d'avaluació són a
[`docs/models.md`](docs/models.md). **SAM 3** hi figura com a candidat pendent
d'integració, separat dels models executables.

```bash
make models
make model MODEL=solarseg
make model MODEL=sam3
# Mateixes llavors i motor canònic; cada variant té un run revisable propi.
make compare-models PROJECT=tarragona MODELS="solarseg owlv2" COUNT=5 RUN_ID=models-5
```

La comparació genera `comparison.csv` i `comparison.yaml`, configuracions
efectives i un directori `runs/` amb els resultats de cada variant. Són mesures
exploratòries de recompte, temps i recursos; la precisió requereix anotacions
de referència independents. El resultat de producció a `dist/` no es modifica.

El mateix contracte declara `input_preprocessing`. SolarSeg i YOLO-World
redimensionen el retall a una entrada quadrada configurable, GroundingDINO usa
costat curt i costat llarg màxim configurables, i OWLv2 usa una entrada fixa de
960 px. El workbench mostra aquesta transformació per model i el preflight la
resumeix abans d'executar; les caixes es reprojecten sempre a les coordenades
del retall original.

## Inici ràpid

Les operacions habituals es fan amb **Make**. Docker queda encapsulat darrere
dels objectius; cal tenir Make i Docker amb Compose disponibles.

Els pesos descarregats de SAM2 i YOLO-World es traslladen a la memòria cau
configurada fins i tot quan la descàrrega i `sandbox/models` són en volums Docker
diferents; la còpia es completa abans de publicar el fitxer a la memòria cau.

```bash
make build
make up
make status
make missions

# Generar una prova municipal de 5 llavors (també SAMPLES=25)
make vila-seca-test SAMPLES=5

# Revisar en http://127.0.0.1:8000/review, triant el resultat de la prova.
# Després exportar només les geometries acceptades amb revisió final:
make vila-seca-export SAMPLES=5
make down
```

`make up` espera que la web responga correctament i la deixa en segon pla.
`make serve` la manté en primer pla; `make logs` segueix els logs. `make down`
atura els serveis sense eliminar les dades persistents, els pesos ni la cache.
`make serve-up` i `make serve-down` són àlies. `PORT=8001` canvia el port local;
`WEB_CONFIG` selecciona un altre YAML i `WEB_CONTAINER_PORT` ha de coincidir
amb el port intern declarat en eixe YAML. Per a GPU, usar
`make up SERVICE=segmentation` o `make mission-test SERVICE=segmentation ...`.
El valor habitual és CPU i no necessita una GPU per arrancar.

Una **missió** és un projecte persistent. Les ordres són independents de la
classe dels objectes; les llavors, fonts, models, vocabulari i paràmetres es
declaren al `project.yaml`. Generació FV és el cas actual dels adaptadors
especialitzats; aquest embolcall operatiu no afegeix generadors d'altres classes.

```bash
make mission-init PROJECT=la-meua-missio IMAGERY_SOURCE=geotiff_collection
# Configurar project.yaml o usar el formulari de la web abans d'executar.
make mission PROJECT=la-meua-missio
make mission-export PROJECT=la-meua-missio

# Prova d'una missió, amb un resultat propi sense substituir dist/:
make mission-test PROJECT=tarragona COUNT=5 TEST_RUN_ID=prova-5
make mission-export PROJECT=tarragona TEST_RUN_ID=prova-5
```

Els accessos `vila-seca-*` usen el projecte base `tarragona` i les definicions
`tests/vila-seca-5/test.yaml` o `tests/vila-seca-25/test.yaml`. El filtre
`municipality: Vila-seca` i la llavor aleatòria queden versionats. Els outputs
van a `projects/tarragona/sandbox/tests/vila-seca-5/` o `vila-seca-25/`.
Hereten les fonts, els models i l'entorn del projecte base, incloent-hi el
Cadastre si està activat: una fallada del servei no el desactiva automàticament.
No sobreescriuen una prova existent; es pot indicar un `TEST_RUN_ID` nou o,
explícitament, `OVERWRITE=1`. Si s'usa un identificador nou, cal reutilitzar-lo
en revisar i exportar.

Amb la web aturada, `make vila-seca-review SAMPLES=5` serveix directament el
GeoPackage d'eixa prova. `make mission-review PROJECT=nom` fa el mateix per a
un resultat real; `TEST_RUN_ID` selecciona un resultat de prova.

Altres proves integrals:

```bash
make repository-smoke
make repository-test
make repository-review
make repository-test REPOSITORY_TEST_CONFIG=tests/repository/hundred-clustered/test.yaml
```

El workbench usa `salabret-web.yaml` per definir host, port, arrel de
projectes, arrels de descoberta dels `review.gpkg`, arrels d'entrada SIG,
base de dades de jobs, directori de logs i concurrència. L'explorador només
pot navegar les arrels `storage.input_roots` i retorna identificadors d'arrel
més rutes relatives; rebutja `..`, symlinks i qualsevol ruta fora d'aquestes
arrels. Les tres vistes comparteixen el mateix
servidor: `/segment`, `/review` i `/analysis`. `review serve` continua sent una
eina independent per servir un paquet o un arbre de paquets portables. Docker
publica el port només a `127.0.0.1:8000`; abans d'exposar-lo a una xarxa cal
afegir autenticació i una política d'accés adequada.

El flux del workbench és `projecte editable -> execució -> revisió -> mètriques`:

- **Projectes** crea la configuració persistent de llavors, ortofoto, entorn
  espacial neutral, xips, models i vocabulari zero-shot. El selector SIG
  descobreix capes, geometria, CRS i camps de GPKG, SHP, GeoJSON, GML i els
  altres formats vectorials admesos per Fiona. Cada projecte representa una
  única configuració editable fins que s'executa i escriu directament a
  `projects/<slug>/dist/`. Després queda immutable; per comparar o corregir una
  configuració cal duplicar el projecte. SolarSeg genera propostes amb màscara
  sense vocabulari; tots els models zero-shot hereten el vocabulari general i
  mantenen paràmetres independents, però només avaluen les propostes
  especialitzades i els possibles confusors. La mostra de llavors es configura en un diàleg compacte,
  amb accessos directes a proves de 5 o 10 llavors abans d'ampliar l'experiment.
- **Revisió** mostra tots els projectes, inclosos els que encara no tenen cap
  `review.gpkg`, i només habilita l'edició quan se selecciona un resultat revisable.
- **Mètriques** treballa per projecte i resultat; separa geometries originals,
  editades i manuals, i calcula distribucions de confiança contra les decisions
  humanes quan el paquet conserva lineage als scores dels models.

Per crear un projecte nou:

```bash
make mission-init PROJECT=nou-projecte IMAGERY_SOURCE=wms
```

`project run` executa exclusivament el `project.yaml` desat; només accepta
`--operator` repetible com a metadada de llançament i rebutja un projecte que ja
té outputs. El workbench exigeix escriure exactament el slug abans d'eliminar
tota la carpeta gestionada. L'equivalent no interactiu és
`make cli ARGS='project delete <slug> --yes'`.

`selection.filters` combina totes les condicions amb AND. El format històric
`{municipality: Vila-seca}` continua sent una igualtat. Per a operadors
explícits s'utilitza `{score: {operator: gte, value: 0.8}}`; s'admeten `eq`,
`ne`, `gt`, `gte`, `lt` i `lte`. Les comparacions ordenades són numèriques, i
els booleans utilitzen `eq` o `ne` amb `true` o `false`.

## Imatgeria

Cada projecte declara fonts disponibles però selecciona exactament una amb
`imagery.source`. No hi ha fallback automàtic entre fonts:

- `geotiff_collection`: GeoTIFF, COG, JP2, VRT o IMG descoberts recursivament.
- `wms`: finestres exactes descarregades d'un servei OGC WMS.
- `mgrs_1k_wms`: WMS materialitzat per cel·les MGRS internacionals d'1 km.
- `coord_1k_wms`: WMS materialitzat per cel·les oficials `COORD_1K` reutilitzables.

El workbench permet triar explícitament WMS amb cache MGRS, cache anterior
COORD_1K, WMS directe o una
col·lecció de carpetes locals.
Prioritza el tipus, el nom visible i l'URL WMS completa; les metadades de
proveïdor, producte, any i llicència queden en un bloc secundari. El formulari
mostra el perfil físic propi de cada model. `pipeline.crop_profiles` només permet
calibrar aquests perfils de manera explícita; no existeix un retall compartit.
CRS, resolució, data o edició, atribució i llicència són explícits: la interfície
no els dedueix del territori, del nom d'una capa ni d'una altra metadada. Cal
desar i superar el preflight abans d'habilitar l'execució.

Una font local manté un catàleg incremental SQLite/RTree amb ruta, CRS,
bounds, resolució, dimensions, bandes, nodata, mida i `mtime`. Els rasters no es
llegeixen completament durant l'escaneig. Si diverses peces cobreixen una
finestra, es crea un mosaic determinista sobre una graella comuna. El manifest
de cada mostra registra les peces i la font utilitzades.

Els tests integrals seleccionen explícitament el WMS fix de 2024 i la font
MGRS. Les cel·les d'1 km es conserven sota `sandbox/imagery-cache/`, fora del cicle de vida
dels projectes. La clau incorpora servei, capa, versió, estil, CRS, resolució i
revisió. Les misses tenen bloqueig per cel·la, escriptura atòmica, pausa global
entre processos, reintents i timeouts; el mode offline exigeix que totes les
cel·les necessàries ja siguen vàlides en cache. Una col·lecció d'ortofotos local
no executa peticions WMS ni consulta aquesta cache remota: llegeix i mosaica els
fitxers configurats amb el seu catàleg espacial local.

### Calada, dataset i cobertura territorial

La calada és el flux actual: llavors → unitats d'anàlisi → adquisició de la
imatgeria necessària → retalls dels models → màscares → revisió i exportació.
La preparació d'un dataset d'entrenament és una fase posterior i independent:
congela les etiquetes revisades i la imatgeria, comprova la cobertura de cada
finestra amb el seu marge i defineix particions espacials abans de generar
retalls amb solapament. La inferència territorial contínua serà un altre flux;
actualment la pipeline executa inferència guiada per llavors.

La cache d'1 km pot alimentar les fases posteriors sense tornar a descarregar
els mateixos píxels. Un VRT per font, edició, CRS i resolució ofereix una vista
contínua de les cel·les disponibles: és un índex derivat, no una còpia de les
imatges ni una garantia de cobertura completa. Els buits han de quedar
marcats com a invàlids. El solapament correspon a les finestres dels models,
que poden travessar límits entre cel·les; no cal duplicar les vores dels TIFF.
La col·lecció local ja admet VRT, però la generació i actualització d'aquest
índex encara no formen part automàtica de la pipeline.

El WMS del navegador no ompli aquesta cache. Abans de preparar un dataset cal
comprovar també les geometries digitalitzades manualment i adquirir les
cel·les que falten, incloent-hi el marge de les finestres d'entrenament. Per a
reproduïbilitat cal preservar els TIFF, les metadades i els checksums en un
magatzem durador; el VRT sol no és suficient. `sandbox/imagery-cache/` continua
sent la ubicació actual, no un arxiu immutable del dataset.

La font `mgrs_1k_wms` usa MGRS d'1 km amb WGS84 i un CRS UTM/UPS explícit:
EPSG:32601–32660 al nord, EPSG:32701–32760 al sud, o EPSG:32661/32761 als pols.
El motor de cache està desacoblat de la graella i del proveïdor. La identitat
inclou servei, capa, edició, CRS, resolució i definició de la graella. La
implementació enumera quadrats projectats complets i identifica cada cel·la
pel seu centre a precisió d'1 km; els retalls poden travessar-ne les vores.
No es tria ni es canvia de fus implícitament. Un projecte que travesse fusos
necessita una política explícita de partició o reprojecció; un VRT no la resol.

Exemple d'una font, dins `pipeline.imagery.sources` (cal seleccionar el mateix
`name` amb `pipeline.imagery.source`):

```yaml
- type: mgrs_1k_wms
  name: ortho-2024
  service_url: https://geoserveis.icgc.cat/servei/catalunya/orto-territorial/wms
  layer: ortofoto_25cm_color_2024
  crs: EPSG:32631
  tile_resolution_m: 0.25
  cache_root: repository://sandbox/imagery-cache
  cache_revision: '2024'
```

El CRS de la font ha de ser admès pel WMS. Un projecte pot conservar un altre
CRS de treball: les finestres es transformen explícitament en llegir-les. La
font anterior `coord_1k_wms`, limitada a EPSG:25831 i a l'extensió catalana,
continua admesa per llegir configuracions existents; les seues cel·les no es
reinterpreten com a píxels WGS84 encara que tinguen el mateix identificador.
La nova font usa un namespace propi. La biblioteca MGRS s'instal·la des de
`requirements-grid.txt` i està inclosa en la imatge Docker.

Referències: [MGRS i UTM/UPS (NGA)](https://earth-info.nga.mil/?action=coordsys&dir=coordsys)
i [mosaics virtuals GDAL](https://gdal.org/en/stable/programs/gdalbuildvrt.html).

Quan `pipeline.parcels.enabled` és cert, les llavors consulten el WFS 2.0 oficial
de la Dirección General del Catastro en el CRS projectat del projecte, o una
instantània local configurada amb `path`, `layer` i `id_attribute`. Les llavors
contingudes per la mateixa parcel·la es converteixen en una sola unitat abans de
descarregar ortofoto, crear retalls o executar models; si no hi ha parcel·la, una
construcció que continga diverses llavors actua com a fallback. Els candidats
només pròxims no s'agrupen. El context cobreix la parcel·la i els edificis
candidats complets, `context_margin_m` i com a mínim el quadrat definit per
`imagery.context_size_m`. `max_context_width_px` i `max_context_height_px` fan
fallar explícitament els contexts massa grans, sense retallar-los
silenciosament. Les geometries cadastrals són evidència contextual CC BY 4.0,
no una validació de la realitat física, jurídica o econòmica. Una resposta WFS
vàlida indexa la geometria completa de totes les parcel·les retornades: una
llavor posterior que cau dins una parcel·la coneguda reutilitza els mateixos
bytes, conserva la petició HTTP real en les metadades i rep una cache pròpia,
sense una segona descàrrega. `pipeline.parcels.cache_dir` manté aquestes
respostes al nivell del projecte perquè les proves de 5 i 25 llavors i el run
final les compartisquen; no forma part dels outputs immutables. Una instantània
local usa directament l'índex del dataset vectorial i no entra en la cache ni en
el codi HTTP del WFS.

L'adquisició d'edificis candidats és una font independent i opcional. Està
desactivada per defecte i només s'activa si se selecciona explícitament una
col·lecció OGC API Features en la GUI; ometre el camp en desar també la
desactiva. No és necessària quan les parcel·les ja proporcionen l'agrupació i
l'extensió desitjades.

`pipeline.spatial_context` és l'alternativa neutral per a projectes nous. Declara
un `name`, `buffer_m`, `spatial_predicate` i una `source` local (`path`, `layer`,
`id_attribute` opcional), WFS (`service_url`, `layer`) o OGC API Features
(`service_url` i filtre CQL2 opcional). Els formats locals admesos són els
vectors que Fiona/GDAL pot inspeccionar, inclosos GPKG, GeoJSON, Shapefile i GML.
El formulari mostra exclusivament els controls compatibles amb el tipus triat:
fitxer i capa inspeccionada per a fonts locals, o URL, capa i identificador per
a serveis remots.
El predicat s'avalua de la llavor a la geometria després de reprojectar-la;
`intersects` és el valor habitual, i també s'admeten `within`, `covered_by` i
`touches`. Les geometries que compleixen la relació s'exporten sense
interpretar-les com a parcel·les o edificis. No amplien l'extensió d'imatgeria.

El workbench carrega els recursos reutilitzables de llavors, imatgeria i context
des dels catàlegs YAML declarats a `storage.resource_catalogs` de
`salabret-web.yaml`. Seleccionar un recurs carrega immediatament la configuració
del catàleg i el seu detall es consulta en un diàleg. **Afig recurs** incorpora una
entrada allowlisted al YAML corresponent; l'eliminació es fa manualment sobre el
fitxer versionat. Cada `project.yaml` conserva una instantània expandida perquè
la pipeline i el CLI no depenguen del workbench ni del catàleg durant l'execució.
Els recursos territorials distribuïts són opt-in i mai s'apliquen implícitament.
Les fonts de punts es presenten com a paquets de llavors; triar el paquet i triar
el subconjunt del run són decisions separades.

## Selecció De Llavors

`selection.count: null` processa tots els punts que passen els filtres. Es pot
limitar amb `--count`, forçar el conjunt complet amb `--all` o aplicar filtres
exactes amb `--source-filter ATTRIBUTE=VALUE`. Les estratègies disponibles són
`source_order`, `maximin` i `random`; aquesta última exigeix una llavor registrada
per reproduir el mateix subconjunt. Amb un `count` finit, `stratify_by` converteix
`random` en un mostreig equilibrat i determinista: barreja cada estrat i els
recorre round-robin fins a completar la quota total, sense reemplaçament.

El repositori distribueix tres configuracions de referència: `vila-seca-5` i
`vila-seca-25` comparen tots els models especialitzats amb OWLv2, i `tarragona`
processa totes les llavors provincials amb SolarSeg i OWLv2. Els casos integrals
independents continuen sota `tests/repository/`.

## Generació de màscares

Els adaptadors especialitzats disponibles actualment proposen objectes
fotovoltaics. El contracte operatiu de missió, la consolidació i la revisió
han de continuar independents de la classe segmentada.

Els models especialitzats s'executen primer sobre graelles físiques pròpies. Els
models zero-shot reben retalls centrats en les propostes especialitzades. La
validació contrastiva conserva scores positius, confusors i context vinculats a
la geometria especialitzada. Aquesta evidència pot donar suport a
`proposal_support`, però no crea candidats independents ni arriba a SAM2.

El llindar de cada detector i l'NMS determinen quines deteccions són candidates.
`segmentation.candidate_policy: all` intenta convertir-les totes en màscara;
`accepted_only` només segmenta les acceptades per la regla automàtica. En els dos
casos es conserva la proposta nativa i la seua decisió a `proposal_masks.geojson`.
La col·lecció habitual de Revisió conté les màscares segmentades, deduplicades i
normalitzades, no necessàriament totes les propostes natives. El grau automàtic
verd, carabassa o vermell ordena i filtra visualment aquesta cua, però no
substitueix la decisió humana.

`automatic_consensus_grade` descriu l'acord sobre l'existència del candidat.
`automatic_review_grade` és la prioritat conservadora de la cua: mai millora el
grau de consens i baixa un verd a carabassa si un validador discrepa o si una
màscara SAM2 queda massa fora del seu prompt. Els llindars geomètrics es
configuren sota `segmentation.quality`; són avisos de revisió, no mètriques
contra veritat terreny.

El run conserva tota l'evidència geomètrica i les decisions automàtiques:

- `detections.geojson`: totes les caixes retornades pels models, incloses les
  suprimides per NMS, amb scores i estat.
- `proposal_masks.geojson`: totes les màscares natives i la seua evidència de
  consens, sense convertir-la en una decisió humana.
- `consensus.geojson`: totes les caixes candidates i el seu grau de consens.
- `masks.geojson`: parts finals, amb IDs de mostra, xip, consens i model.
- `installations.geojson`: candidats globals deduplicats entre totes les
  llavors i agrupats per proximitat, amb lineage a les màscares font.
- `sample_installations.geojson`: agrupació per mostra, només diagnòstica.
- `context.geojson`: geometries de l'entorn espacial neutral amb nom de font,
  atributs originals i lineage de mostra.
- `parcels.geojson`: parcel·les cadastrals que defineixen els contexts.
- `review.gpkg`: totes les capes anteriors, punts originals, entorn, parcel·les,
  edificis, xips, `run_metadata`, propostes i una col·lecció `masks`
  normalitzada per a edició i exportació.
- `run.yaml`: configuració efectiva, revisions, temps, fonts i recomptes.
- `qa/`: galeria SVG/PNG/HTML per inspecció ràpida.

Les capes derivades conserven `source_seed_ids` i `source_fids`; `origins`
manté una feature per llavor encara que diverses compartisquen `sample_id`.

Els llindars de deduplicació i agrupació global viuen sota
`pipeline.consolidation`. `consolidation.duplicates.scope: global` compara totes
les màscares, que és el comportament per defecte. El valor `proposal_model`
manté la deduplicació global entre llavors i xips, però la particiona pel model
especialitzat que va originar cada proposta. Aquest mode conserva una geometria
revisable per model per a comparatives; l'agrupació posterior d'instal·lacions
continua sent conjunta.

## Consolidació Reutilitzable

La consolidació no depèn de la pipeline de detecció. Accepta GeoJSON o
GeoPackage d'altres repositoris, normalitza geometries i CRS, elimina duplicats
globalment i agrupa instal·lacions:

```bash
make consolidate PROJECT=la-meua-missio INPUTS='masks-a.geojson masks-b.gpkg' \
  CRS=EPSG:25831
```

El resultat inclou `installations.geojson` i `installations.gpkg` amb lineage
dels polígons font.

## Traslladar un projecte entre ordinadors

`make mission-export` exporta geometries revisades. Per traslladar **tot el
projecte** amb la seua configuració i estat de treball:

```bash
# Ordinador d’origen; el paquet es crea fora de la carpeta del projecte.
make export PROJECT=la-meua-missio
# Copia dist/transfers/la-meua-missio.salabret.zip a l’altre ordinador.
# Ordinador de destinació, amb Salabret instal·lat:
make import ARCHIVE=dist/transfers/la-meua-missio.salabret.zip
make up
```

`ARCHIVE=ruta/al/paquet.zip` permet triar el fitxer d’exportació. Les rutes han
de ser accessibles dins l’entorn de Make; les rutes relatives al repositori
funcionen en la configuració estàndard. També existeixen `make project-export`
i `make project-import`.

A la web, selecciona el projecte i prem **Exporta el projecte complet**. A
l’altre ordinador, prem **Importa un projecte**, selecciona el ZIP i importa’l.
El projecte i les seues revisions apareixen als selectors després de restaurar.
Cal desar els canvis de configuració i esperar que acabe qualsevol execució
abans d’exportar. La descàrrega es prepara al servidor i el navegador desa el
fitxer sense carregar el paquet complet en memòria.

El paquet inclou tots els fitxers del projecte: vectors, ortofotos locals,
cachés, definicions i resultats dels tests, resultats finals, GeoPackages amb
decisions, revisors i historial. Inclou també els inputs externs configurats i
les cachés compartides de models i imatgeria que existisquen, amb els components
auxiliars dels shapefiles. Les dependències externes passen a rutes relatives
dins del projecte restaurat. Les cachés compartides es copien completes: amb
models i ortofotos, el paquet pot ocupar molts GB. Els directoris interns de
Git, bytecode Python i caché de pytest s’ometen.

La configuració d’origen no es modifica. Els GeoPackages i altres bases SQLite
es copien amb una instantània que inclou les transaccions desades al WAL. El
manifest del paquet conserva els hashes de configuració abans i després de
localitzar les rutes; els runs que coincidien amb la configuració d’origen
continuen coincidint amb la restaurada. Les metadades històriques dels runs
conserven les rutes d’origen com a provenance.

La importació comprova format, rutes, mides i SHA-256 abans de crear el projecte.
Rebutja enllaços i paquets corruptes, i no sobreescriu projectes ni arxius ZIP
existents. Les dades externes exportades des de la web han d’estar sota
`storage.input_roots`; les cachés compartides configurades només poden estar
sota `repository://sandbox/`. El límit web per al ZIP pujat i per al contingut
descomprimit és de 100 GiB, configurable amb
`storage.project_transfer_max_bytes` al YAML web. Els serveis remots continuen
sent remots: el paquet transporta els fitxers disponibles, però no descarrega
cobertura nova ni inclou el programa o l’entorn de Salabret.

## Revisió Leaflet

La revisió usa FastAPI, Leaflet i Leaflet-Geoman. Cada paquet de run és portable:
es pot copiar complet sota qualsevol directori i el seu `review.gpkg` continua
sent autocontingut i directament servible. Manté intactes punts,
caixes, màscares, candidats i metadades, i incorpora `review_items`,
`review_history` i taules d'auditoria. L'estat inicial és `decision=include` i
`review_state=pending`.

En fer clic sobre una màscara, el popup diferencia el segmentador i la proposta
que van produir la geometria representativa de les aportacions de consens i
validació de cada model. La deduplicació selecciona una geometria representant;
no fusiona les geometries de les màscares font.

Els operadors del run i els revisors són identitats diferents. `run.operators`
registra qui va llançar la pipeline; no s'utilitza com a autoria d'una decisió
humana. El selector **Revisor** permet registrar qualsevol nombre de persones.
El primer nom transforma automàticament una col·lecció de màscares encara no
revisada al protocol `all_reviewers_independent`; no hi ha cap pas d'activació.
Cada persona rep totes les màscares i reprén la seua pròpia cua persistent.

Cada decisió es desa independentment a `gr_review_assignments`. La interfície no
mostra les decisions dels altres mentre la ronda inicial és oberta. Quan tot el
roster actiu ha enviat el seu dictamen, la unanimitat produeix un acord i una
majoria estricta produeix el resultat; un empat o els dubtes sense majoria queden
pendents de resolució. `gr_review_outcomes` conserva el resultat per ronda i
`gr_items` només es marca `reviewed` quan la ronda més recent té resultat final.
Els GeoPackages antics amb `double_independent_adjudication` continuen sent
llegibles i executables, però la GUI nova no crea aquest protocol.

Els noms seleccionats a la GUI aporten atribució i traçabilitat, però no són
autenticació. Per a un equip de confiança en un únic ordinador és suficient. El
desplegament local recomanat és un únic procés FastAPI i diversos navegadors
contra un GeoPackage en disc local. No s'ha d'obrir el mateix fitxer per escriure
des de QGIS, un altre servidor o una unitat de xarxa mentre la revisió està activa.

La geometria canònica queda congelada durant la ronda independent. **Edita** i
**Crea nova** desen propostes atribuïdes a `gr_geometry_proposals`, invisibles a
la resta de l'equip en la vista de Revisió. Cada revisor només pot consultar les
seues decisions, edicions i màscares noves. La consolidació és una fase separada
que pot materialitzar o rebutjar cada proposta. Una proposta materialitzada
conserva l'autoria, actualitza o crea una única geometria canònica i genera una
ronda curta de revalidació només per als elements canviats. Anàlisi mostra
decisions, propostes, contribucions materialitzades i la traça d'elements per
revisor.

#### Desplegament en xarxa (futur)

Una publicació multiusuari en un Droplet de DigitalOcean requerirà autenticació
real i substituirà el GeoPackage viu per PostgreSQL/PostGIS com a font de veritat.
FastAPI haurà d'aplicar identitat de sessió, permisos, transaccions i bloqueig
optimista al servidor; PostGIS conservarà geometries, rondes, assignacions,
propostes i auditoria. Els GeoPackages continuaran sent el format portable per a
importació, exportació, instantànies i arxiu, però no una base compartida amb
diversos escriptors. El desplegament també haurà d'incloure TLS, còpies de
seguretat verificades, secrets fora del repositori i restauració provada abans
d'obrir l'accés extern.

La interfície descobreix els GeoPackages de revisió per les seues taules internes,
sense dependre de `project.yaml`, i ofereix selectors de grup de resultats i
resultat revisable. La capa `spatial_context`, quan existeix, apareix com a
**Entorn espacial** sense pressuposar-ne la semàntica.
El flux habitual només mostra col·leccions `mask_output`: les parts crues
solapades s'uneixen globalment i el MultiPolygon es descompon en polígons
disjunts. `proposals` es conserva dins del GeoPackage com a evidència per a GIS,
API i exportació avançada, però no apareix al selector habitual. Les àrees en m²
es recalculen des de cada geometria de revisió i després de cada edició;
`masks.geojson` i la galeria continuen conservant les parts originals i el
lineage.

```bash
# Descobrir recursivament els paquets amb el workbench
make up

# Descobrir paquets sota altres arrels configurades en storage.review_roots
make up WEB_CONFIG=salabret-web.yaml

# Mantindre el mode directe per a un únic GeoPackage
make review REVIEW_WORKSPACE=sandbox/repository-tests/fifty-random/review.gpkg

# Exportar només geometries revisades
make review-export \
  REVIEW_WORKSPACE=sandbox/repository-tests/fifty-random/review.gpkg \
  COLLECTION=masks DELIVERABLE=sandbox/repository-tests/fifty-random/reviewed.geojson

# Materialitzar les decisions humanes sobre propostes natives
make review-export \
  REVIEW_WORKSPACE=sandbox/repository-tests/fifty-random/review.gpkg \
  COLLECTION=proposals DELIVERABLE=sandbox/repository-tests/fifty-random/reviewed-proposals.geojson
```

El botó **Exporta revisades** descarrega un GeoJSON de les màscares acceptades
amb revisió final de la col·lecció seleccionada, independentment dels filtres
visuals. Les pendents, descartades, marcades amb dubte i propostes geomètriques
encara no consolidades no s'hi inclouen. Si no hi ha cap màscara exportable o hi
ha solapaments, la web mostra el motiu sense descarregar cap fitxer.
Amb un sol revisor, acceptar o descartar finalitza cada màscara immediatament;
els dubtes continuen pendents. Amb diversos revisors, cada màscara necessita el
dictamen de tots els assignats i unanimitat o majoria estricta per obtenir un
resultat final exportable.

El botó amb icona de taula sota els controls de vista mostra o oculta el resum
de la màscara activa al mapa principal, també en vista partida. Mostra el model
que origina la geometria representant, el segmentador, l'àrea, el score de la
proposta i els estats de confiança i revisió. El filtre de models usa aquest
origen geomètric; els models que només aporten suport o validació continuen
figurant en l'evidència però no compten com a generadors de la màscara. La pestanya
Metadades conserva el detall complet amb columnes proporcionades i scroll.
La configuració mostra sempre el resum d'ortofoto i entorn espacial desats,
encara que no coincidisquen exactament amb el catàleg, i permet consultar-ne el
detall quan el resultat ja és immutable.

Dreceres principals: `Enter` accepta i avança, `Delete/Supr` exclou amb motiu i
les fletxes naveguen. `Ctrl` + clic alterna màscares individuals i `Shift` +
arrossegament selecciona les màscares que intersecten una caixa; els dos modes
també tenen botons persistents. Acceptar, descartar, desfer o marcar un dubte
s'aplica a tota la selecció dins una única transacció, mentre que l'edició exigeix
una o més geometries seleccionades i desa només les que han canviat. Durant
l'edició, la resta de controls queden bloquejats. El descart permet combinar
motius canònics en anglès i exigeix text per a `other`. `Ctrl+Z` recupera la
instantània anterior completa com una nova versió `undone`, sense eliminar
historial. Cada canvi crea una versió i una entrada d'auditoria; els conflictes
d'edició es rebutgen amb control de versió optimista. L'export final falla si
queden geometries actives solapades per damunt de la tolerància configurada.
El panell de treball pot filtrar per pendent, acceptada, descartada, editada,
creada manualment o marcada amb dubte, i combinar-ho amb el grau automàtic verd,
carabassa o vermell. `Dubte` registra si cal documentació, treball de camp o
revisió general i manté l'element pendent, fora dels exports `reviewed_only`. La
nomenclatura dels colors no atribueix una regla de consens fixa; la regla
automàtica efectiva es conserva separadament a les metadades. La
navegació visual separa els dos significats: el contorn conserva sempre el grau
automàtic, mentre que un distintiu al centroide usa blau per a acceptada, roig
per a descartada i morat per a dubte. El `+` indica creació manual i el llapis
edició geomètrica; les pendents no mostren distintiu. La selecció usa cian
independent.
El mapa conserva el nivell de zoom. Els controls compactes permeten ajustar les
màscares seleccionades, ajustar els xips, ampliar una caixa arrossegada o
recórrer l'historial temporal de vistes de la sessió. `Anar a…` navega per la
posició visible o per ID complet o parcial; la posició i els pendents del
comptador sempre corresponen als filtres actius.
L'export de `proposals` exigeix sempre `--reviewed-only`: pot incloure un vermell
acceptat i excloure un verd descartat, però mai exporta propostes pendents.
Descartar és sempre una operació lògica: la geometria continua a `review_items`
i totes les versions es conserven a `review_history`. El selector de capes de
Leaflet permet comparar punts, caixes, propostes rebutjades i màscares finals.
El servidor confirma immediatament l'estat canònic i l'auditoria dins del
GeoPackage, però reconstrueix els mirrors GIS derivats `review_items` i
`review_history` en tancar-se; una arrancada posterior també els repara després
d'un tancament abrupte.

### Treball Futur: Etiquetes Per A Nous Models

La vectorització dentada d'una màscara ràster no s'ha de confondre amb un error
geomètric: qualsevol diagonal rasteritzada torna a quantitzar-se sobre la graella.
Per investigar si unes vores regularitzades milloren l'entrenament sense imposar
formes falses, es conservaran separades tres representacions:

- `native_mask`: resultat immutable del model, amb resolució i lineage complets.
- `reviewed_mask`: correcció humana que representa l'evidència visible.
- `regularized_footprint`: derivat opcional per a cartografia o entrenament
  experimental, mai substitut de la màscara nativa.

La regularització candidata haurà d'estar lligada al GSD, amb una tolerància
inicial de `0.5-1 píxel`, preservar parts, buits i topologia, i mantindre la
diferència dins d'una banda d'un píxel al voltant de la frontera. L'ajust a
orientacions dominants només s'aplicarà a formes clarament rectangulars i amb
previsualització reversible; no s'ompliran automàticament separacions entre
files, teulada o ombres.

Abans d'adoptar-la per a entrenament cal comparar, amb la mateixa partició
geogràfica, etiquetes natives, simplificades i regularitzades. L'avaluació ha
d'incloure IoU/Dice, Boundary IoU o Boundary F1, Hausdorff 95, error d'àrea i
proves creuades a diferents GSD. Referències de partida: [Boundary
IoU](https://arxiv.org/abs/2103.16562),
[PointRend](https://arxiv.org/abs/1912.08193) i
[SegFix](https://arxiv.org/abs/2007.04269).

## Tests

```bash
# Suite ràpida, sense xarxa ni pesos
make test

# Blocs específics
make test-python PYTEST_PATHS='tests/project tests/pipeline tests/salabret_masks tests/salabret_review'

# Benchmark optatiu CPU; carrega pesos
make benchmark
```

## Dades I Git

- `projects/` i les definicions `test.yaml` es versionen.
- Les ortofotos pesants sota `projects/*/data/orthophotos/` no es versionen.
- Cada `projects/<slug>/sandbox/` és temporal i s'ignora.
- Cada `projects/<slug>/dist/` conté els resultats reals del projecte.
- El `sandbox/` arrel conté pesos compartits i tests del repositori, mai resultats
  reals d'un projecte.

## Mòduls Històrics

El CLI conserva `run --module langsam`, `modules`, `analyze` i les eines de
descàrrega per als workflows modulars existents. La configuració d'aquests
mòduls continua a `config.yaml` i `modules/<nom>/config.yaml`; els projectes
persistents usen exclusivament `projects/<slug>/project.yaml`.

La comparació reproduïble de models està documentada a
[`MODEL_COMPARISON.md`](MODEL_COMPARISON.md).

## Llicència

Privada, ús intern.
