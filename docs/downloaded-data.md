# Dades descarregades: contracte d'entrada

[Pantena](https://github.com/benizar/pantena) és el repositori independent
d'adquisició i preparació de datasets, allotjat en privat al mateix compte
que Salabret. Té Make, CLI, adaptadors, manifestos i tests propis, i pot preparar
dades també per a Raster Vision. El checkout recomanat és `../pantena`.

```bash
git clone git@github.com:benizar/pantena.git ../pantena
make map-sources
make acquisition-help COMMAND=download
```

Cal un compte de GitHub autoritzat per clonar-lo. Per usar una altra ubicació,
passa `ACQUISITION_DIR=/ruta/a/pantena` als targets de Salabret.

El Make de Pantena admet selecció directa, sense preparar primer un YAML:

```bash
make -C ../pantena plan PROVIDER=icgc YEAR=2024 \
  MUNICIPALITIES="43171 43148" ID=ortos-locals DATA_ROOT=/disc/dades
make -C ../pantena download ID=ortos-locals DATA_ROOT=/disc/dades
make -C ../pantena help COMMAND=download
```

També admet `PROVINCES`, `SHEETS` i `YEARS`. `SHEETS` exigeix `SHEET_GRID`:
`MTN50` a IGN (1:50.000), `ICGC50K` a ICGC (1:50.000, IDVISREL) o `ICGC5K`
(1:5.000, IDABS). La selecció es guarda com
`DATA_ROOT/ID/job.yaml`; el mateix ID reprén el treball i no pot canviar de
selecció. `CONFIG=...` continua sent una alternativa completa, no combinable
amb aquests arguments. L'ajuda per seccions i comandaments segueix la convenció
de `mpglt-manager`; no executa Docker ni descarrega dades.

Pantena genera un graf Make amb un target per descàrrega. Si s'esborra un
original, només es torna a obtenir aquella peça. Els estats de descàrrega correcta
i de reintents esgotats es desen separadament; `retry-failed` reobri només els
fallits. Les URL exactes queden al pla i cada font té un YAML propi a
`datasources/`. No cal mediació d'IA per executar el flux. Vegeu la
[guia de fonts i dependències](https://github.com/benizar/pantena/blob/main/docs/datasources-and-make.md).

`make -C ../pantena map-sources` mostra l'arbre de
proveïdors, productes, accessos i edicions, amb filtres `PROVIDER`, `PRODUCT` i
`YEAR`. No usa xarxa, Docker ni agents; distingeix descàrrega automàtica,
autorització/reCAPTCHA, proves, fallades observades i adaptadors pendents.
Els mòduls específics són a `pantena/sources/<proveïdor>/`; els YAML a
`datasources/<proveïdor>/<producte>/<accés>/source.yaml` i `editions/<any>.yaml`.
Producte i accés són independents: PNOA agrupa originals i WMS. L'arbre mostra
àmbit i resolució: ICGC és Catalunya, Catastro exclou País Basc/Navarra i les
col·leccions MDT nacionals distingeixen Península/Balears de Canàries.

## No confondre les geometries

| Dada | Configuració actual | Funció |
| --- | --- | --- |
| Llavors o pistes de cerca | `pipeline.source` | On iniciar la cerca; no són etiquetes de veritat terreny |
| Geometries d'agrupació/extensió | `pipeline.parcels` / recurs `extent_local` | Agrupar llavors i ampliar el context segons parcel·les o altres unitats del paisatge |
| Entorn espacial neutral | `pipeline.spatial_context` / recurs `local` | Atributs i lineage contextuals; no amplia la imatgeria |
| Objectes segmentats | `masks`, `proposal_masks`, instal·lacions | Propostes i resultats revisables |

El nom intern `parcels` es manté per compatibilitat. No s'han convertit les
parcel·les en llavors ni en màscares dels objectes buscats. Un GeoPackage pot
tenir aquestes capes separades; cal seleccionar explícitament la capa adequada.

## Ràsters locals

`geotiff_collection.folders` conserva el nom per compatibilitat i ara admet
**rutes explícites a VRT, GeoTIFF/COG o JP2**, a més de carpetes. Seleccionar
el VRT evita indexar alhora un mosaic i totes les seues peces:

```yaml
imagery:
  provider: ICGC
  product: Ortofoto Territorial RGB descarregada
  year: 2024
  source: ortho-local-2024
  crs: EPSG:25831
  resolution_m: 0.25
  context_size_m: 128
  minimum_coverage: 0.99
  sources:
    - name: ortho-local-2024
      type: geotiff_collection
      folders:
        - /disc/dades/orto-2024/raster/2024/mosaic.vrt
      catalog_path: sandbox/cache/ortho-index.sqlite
      resampling: nearest
```

El VRT no conté les imatges: referencia els originals. Salabret comprova les
dependències locals i invalida la caché si canvia una peça, encara que l'XML
del VRT siga el mateix. No usa una font WMS com a fallback. L'exportació completa
transporta també les peces referenciades i reescriu les rutes del VRT perquè
siguen relatives dins del projecte restaurat. Els VRT remots o amb funcions de
píxel executables no formen part d'aquest contracte d'entrada local.

Els adaptadors d'inferència actuals usen tres bandes d'imatge; RGB/IRC, bandes
multiespectrals i imatges històriques d'una banda no són intercanviables sense
preparació explícita. Un VRT pot ser vàlid per a GDAL i no ser una entrada
adequada per a un model concret.

## GeoPackage de context

El producte vectorial recomanat és un GeoPackage amb capa poligonal
`context_units`, CRS declarat, índex espacial RTree i identificadors originals
conservats. Per agrupar i ampliar el context:

```yaml
parcels:
  enabled: true
  path: /disc/dades/cadastre/context.gpkg
  layer: context_units
  cache_dir: sandbox/parcel-cache
  query_buffer_m: 10
  context_margin_m: 16
```

Unir els GML significa incorporar els elements al mateix dataset, **sense
dissoldre els límits de les unitats**. Pantena afegeix municipi, actiu i
edició de procedència; conserva els originals i registra els hashes. Els codis
INE i cadastrals tenen espais d'identificació diferents: no es converteixen
assumint que el nombre coincideix.

## Disc extern, Make i web

```bash
make up DATA_ROOT=/disc/dades WEB_CONFIG=salabret-local.yaml
# La mateixa ruta queda disponible per a les missions i les proves:
make mission-test PROJECT=exemple DATA_ROOT=/disc/dades
```

Make munta `DATA_ROOT` com a lectura en la mateixa ruta absoluta dins del
contenidor. La configuració web ha d'aprovar explícitament aquest directori:

```yaml
storage:
  input_roots:
    - id: prepared-data
      label: Dades locals preparades
      path: /disc/dades
  # La resta de paths i opcions continuen sent els del YAML web complet.
```

En «Afig recurs» d'imatgeria, el botó «Selecciona VRT / GeoTIFF / JP2» obri
l'explorador del servidor dins d'aquestes arrels. Llegeix CRS, GSD i bandes; cal
completar l'any, producte i atribució a la fitxa. Els GeoPackages s'exploren com
abans, distingint capes de llavors i capes d'agrupació/extensió. Pantena
també genera catàlegs `salabret-resources.yaml` del tipus `imagery_sources` o
`context_sources`, que es poden assignar a `storage.resource_catalogs`.

## WMS i radiometria

WMS queda com a via de proves i visualització. La inferència i els futurs
entrenaments han de seleccionar explícitament els originals locals. Una
resposta WMS pot incloure renderitzat, remostreig, estils o conversió de bandes;
no es pressuposa equivalència pixel a pixel amb l'arxiu publicat.

Descarregar l'original publicat tampoc equival a obtenir dades crues del sensor:
una ortofoto ja és un producte ortorectificat i pot estar equilibrada
radiomètricament pel proveïdor. Pantena no afegeix un estirament de color.
El remostreig, la selecció/normalització de bandes i el preprocessament dels
models s'han de registrar i compartir entre entrenament i inferència.

## Estat dels proveïdors a Pantena

- Catastro: ATOM real per oficines i municipis; ZIP → GML → GeoPackage indexat.
  És una instantània actual amb data d'edició, no una anualitat històrica triable.
  També hi ha edificis i parts d'edificis, amb selecció explícita del GML i capa;
  els serveis de la DGC no cobreixen País Basc ni Navarra.
- ICGC: descobriment d'edició exacta i selecció espacial automàtica per municipis,
  províncies, fulls o bbox. Extracció GeoTIFF per quadrícules des del servei
  d'originals publicat per OpenICGC, sense descarregar l'arxiu regional complet.
- IGN: descobriment i paginació automàtics de fulls COG de PNOA anual per any,
  territori INE o full MTN50. La descàrrega binària del portal exigeix actualment
  autorització de navegador amb reCAPTCHA: s'accepten URLs autoritzades o es
  registren els originals descarregats amb la cistella oficial. No es presenta
  aquesta fase com a descàrrega desatesa completa.
- OGC: adaptadors separats WMS de proves, WFS poligonal paginat i WCS de
  cobertures. El WCS MDT del IGN anuncia una cobertura de 25 m, però la mostra
  real no respectà la resolució/extensió sol·licitades i es rebutjà. El MDT
  d'una banda no es presenta com a ortofoto RGB per a Salabret.
- API REST: adaptadors Features i Coverages implementats. Les mostres reals
  produïren MDT25 amb VRT, dues unitats administratives i cinc polígons de SIOSE.
  Coverages usa el perfil documentat de `bbox-crs` numèric; l'error anterior amb
  URI no es generalitza al servei. Hi ha MDT de diverses resolucions i àmbits.
- Elevacions: MDT ICGC de 5/15 m per WCS/ArcGrid, amb mostra de 5 m verificada.
  MDS IGN i models litorals ICGC tenen els límits i integracions pendents marcats
  explícitament. Usos i cobertes del sòl són productes SIOSE AR 2017 diferenciats.

Configuració i detalls: [automatització d’ortofotos](https://github.com/benizar/pantena/blob/main/docs/automatic-imagery.md).

Catàleg, àmbits i estat dels accessos:
[productes i vies d'accés](https://github.com/benizar/pantena/blob/main/docs/products-and-access.md).

La publicació del codi no inclou originals descarregats, autoritzacions ni datasets locals. No s'ha iniciat una descàrrega massiva.
