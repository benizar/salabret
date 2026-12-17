# Prova local: tres llavors, un detector, màscares reals

**Des del checkout:** connecta el disc de Pantena amb l’ortofoto ICGC de Tarragona de 2024 i prepara l’entorn amb `make build`.
La prova usa les llavors **10825, 19903 i 11266** de la capa provincial completa `pv_installations_2024` que ja és al repositori.
Llegeix tres finestres del VRT muntat a `/data` en lectura. No executa cap projecte de l’usuari ni consulta cartografia remota.
La configuració reproduïble és a `tests/repository/tarragona-mask-smoke/test.yaml`.

```bash
make model-weights
make tarragona-mask-smoke DATA_ROOT=/ruta/al/disc DEVICE=cpu
```

`make models` indica els models implementats. `make model-weights` inspecciona només la memòria cau: **present** són els fitxers de pesos
de la revisió configurada; **SHA-256 OK** significa que coincideixen amb l’empremta declarada. No descarrega res ni avalua processadors
o tokenitzadors. `MODEL_CACHE=...` permet consultar una altra memòria cau visible al contenidor. Amb SolarSeg, la primera calada descarrega
`best.pt` (23.815.362 B) si cal i el verifica abans de carregar-lo. Els pesos no van ni al Git ni al `.deb`.

### Portar la prova al segon PC

Copia `sandbox/models/huggingface/models--finloop--yolov8s-seg-solar-panels/` a la mateixa ruta del checkout al destí, **conservant els
enllaços i `blobs/`** (per exemple amb `rsync -a`). Per a la GUI instal·lada, la ruta equivalent és
`~/.local/share/salabret/runtime/models/huggingface/` per defecte. El paquet de projecte en mode `reference` no transporta aquesta memòria cau.
La finestra de desenvolupament (`make dev`) usa `~/.cache/salabret/dev/models/huggingface/` per defecte; `make up` usa la del checkout.
En portar una memòria cau d’un projecte antic, copia només el directori del model, sense moure l’original.

```bash
make model-weights
make tarragona-mask-smoke DATA_ROOT=/ruta/al/disc SERVICE=segmentation DEVICE=cuda OFFLINE=1 TEST_RUN_ID=solarseg-gpu
```

`OFFLINE=1` desconnecta la xarxa del contenidor de prova: prepara abans la imatge de Docker, els pesos i el disc d’imatges.
Per a CUDA cal una NVIDIA compatible, el controlador de l’amfitrió i NVIDIA Container Toolkit. Sense CUDA pots usar
`DEVICE=cpu` amb el servei per defecte. Amb `DEVICE=cuda` la prova avisa amb un codi d’error si el detector ha hagut de tornar a CPU.
`TEST_RUN_ID` crea un altre resultat. No cal sobreescriure l’anterior.

El perfil executa **només SolarSeg**, amb un xip natiu de 80 m (320 × 320 px a 0,25 m/px) per llavor i una entrada de model de
512 × 512 px. No hi ha models zero-shot. SolarSeg genera màscares natives i, si tots els candidats en tenen, no cal carregar SAM2.
Per provar la GUI amb aquest maquinari, des del checkout usa `make up DATA_ROOT=/ruta/al/disc SERVICE=segmentation`;
amb el paquet d’escriptori, `SALABRET_DATA_ROOT=/ruta/al/disc salabret --gpu`.

### Què s’ha mesurat

En una execució sense xarxa amb **Intel i5-8265U, CPU**, el motor ha trigat **35,35 s** incloent preparació, escriptura i una fitxa HTML;
el detector, **3,65 s**. Pic RSS del procés: **834 MiB**. S’han comptat **21 màscares natives**, **20 màscares deduplicades** i
**12 agrupacions candidates**. El GeoPackage conté 21 geometries de màscara pendents de revisió. No és una mesura de precisió ni de VRAM.

Els productes queden a `sandbox/repository-tests/<run-id>/`: `qa/index.html` (vista visual), `masks.geojson` (parts), `review.gpkg`
(revisió) i `run.yaml` (model, llindar, dispositiu efectiu, temps, errors i memòria). Al PC nou consulta `models.solarseg.device` i,
quan s’use CUDA, `hardware.gpus[].peak_memory_allocated_bytes` i `peak_memory_reserved_bytes` de PyTorch.
Si falta VRAM, prova una mida d’entrada menor amb el mateix detector o CPU; menys llavors escurcen la prova però no fan cabre uns pesos massa grans.
Per obrir les màscares de la prova des del checkout: `make repository-review REPOSITORY_TEST_RUN_ID=tarragona-mask-smoke`.
