# Comparació exploratòria de models FV

## Arquitectura de models

La configuració operativa separa dos rols:

| Rol | Contracte | Models actuals |
|---|---|---|
| Proposta i segmentació | Genera candidats FV; es prefereix una màscara nativa. | SolarSeg; Agademer i DeepPVMapper com a opcions experimentals |
| Evidència de consens | Executa deteccions independents sobre els xips i conserva scores i coincidències, però no veta propostes. | OWLv2, GroundingDINO, YOLO-World i OmDet-Turbo experimental |

Les capacitats es declaren en `modules/<model>/config.yaml` sota
`project_model`. El catàleg de models és a
`salabret_pipeline/model_catalog.py`; un model nou necessita metadades,
configuració versionada i un adaptador que retorne el contracte comú
`RawDetection`. El workbench no configura validació automàtica: combina els
models seleccionats amb consens espacial simètric.

La comparació canònica curta d'OWLv2, GroundingDINO i YOLO-World està descrita a
`tests/repository/zero-shot-validation/README.md`. Processa els mateixos retalls
de SolarSeg per evitar confondre qualitat de proposta amb qualitat de validació.
En 10 casos, GroundingDINO va acceptar 54/54 grups, OWLv2 21/54 i YOLO-World
1/54. Això descarta els llindars compartits per als dos models alternatius, però
no constitueix una mesura de precisió sense revisió humana.

## Comparació històrica

Comparació feta sobre els cinc casos de fum i l'ortofoto ICGC 2024 de
0,25 m/píxel. SolarSeg va generar 19 propostes agrupades en 9 candidats. Les
decisions descrites ací usen llindars exploratoris i no són mètriques de
precisió o recall: els punts font no són veritat terreny.

La comparació original és històrica; els nous artefactes s'escriuen sota
`projects/<slug>/dist/model-comparisons/`.

```bash
docker compose run --rm segmentation \
  python -m salabret project compare-models <slug> \
  --count 5 --device cuda \
  --run-id smoke5-2024-contrast-final
```

## Models

| Model | Revisió immutable | Rol provat | Llicència declarada |
|---|---|---|---|
| OWLv2 | `cfd3195ba4ea9592eec887ded089f4c08eff231d` | Referència contrastiva per retall agrupat | Apache-2.0 |
| OmDet-Turbo Swin-T | `7fe93cecfb770c4d76cf71163956221249cab566` | Segon validador obert de vocabulari | Apache-2.0 |
| DeepPVMapper IGN DeepLab | `cdc499752f52a3ef04b00a64280ae55c16df8c65` | Segmentació específica sobre context fix de 60 m | CC-BY-4.0 |
| Agademer YOLOv8l | `bb18d65e2091dc0a749bbb367401eafef56365c9` | Detector FV alternatiu sobre el context complet | CC-BY-4.0; runtime Ultralytics amb implicacions AGPL |

## Resultats

| Model | Grups corroborats | Temps GPU calent | Lectura del resultat |
|---|---:|---:|---|
| OWLv2 | 7/9 | 20,7 s | Millor separació visual entre patrons FV i les dues ombres sospitoses. |
| OmDet-Turbo | 9/9 | 4,8 s | Retorna 112-166 deteccions per retall i també accepta les ombres; no discrimina amb aquests prompts. |
| DeepPVMapper IGN | 7/9 | 3,4 s | Coincideix amb OWLv2 en 7/9 decisions: perd el FID 5447 i accepta el candidat disputat del FID 16215. |
| Agademer YOLOv8l | 3/9 | 1,3 s | Corrobora amb molt bon solapament tres grups, però no respon als FID 5447 i 18777; recall insuficient per usar-lo com a filtre. |

Els temps exclouen la primera descàrrega dels pesos i no són comparables entre
tasques diferents. OmDet i OWLv2 processen nou retalls; DeepPVMapper processa
nou finestres de 60 m; Agademer processa cinc contextos complets.

## Decisió Operativa

- Mantindre SolarSeg com a generador de propostes i situar OWLv2 primer entre
  les fonts d'evidència per al consens.
- Mantindre OmDet-Turbo desactivat per defecte, però disponible per calibrar-lo
  en projectes curts sense convertir-lo en filtre.
- Mantindre DeepPVMapper desactivat per defecte i respectar el seu contracte de
  retalls de 60 m quan es calibre com a generador de màscares.
- Usar Agademer com a corroboració positiva, mai com a veto: és precís en tres
  grups però perd massa instal·lacions visibles.
- Repetir la comparació amb un conjunt revisat manualment abans de calibrar o
  combinar scores de models diferents.

## Outputs

- `comparison.yaml`: revisions, llicències, paràmetres, temps i recomptes.
- `groups.csv`: scores i decisions per grup.
- `groups.geojson`: la mateixa comparació en geometria EPSG:25831.
- `agademer_detections.geojson`: caixes independents del detector alternatiu.
- `deeppvmapper_masks/`: màscara binària de cada finestra de 60 m.
