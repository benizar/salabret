# Models, procedència i avaluació

## Registre executable

La font de veritat és `modules/<identificador>/config.yaml`. El registre es
descobreix dels fitxers, sense una enumeració de models a Python o JavaScript.
Els mòduls històrics sense camp `catalog` continuen sent independents i no
s'anuncien com a models executables de la pipeline persistent.

| Identificador local | Checkpoint / fitxer | Funció actual |
| --- | --- | --- |
| `solarseg` | [finloop/yolov8s-seg-solar-panels](https://huggingface.co/finloop/yolov8s-seg-solar-panels), `best.pt` | Propostes i màscares natives de panells |
| `agademer` | [agademer/yolo-remote-sensing-photovoltaic](https://huggingface.co/agademer/yolo-remote-sensing-photovoltaic), YOLOv8l fixat al YAML | Propostes FV; filtra la classe configurada |
| `deeppvmapper` | [gabrielkasmi/bdappv-models](https://huggingface.co/gabrielkasmi/bdappv-models), `deeplab_ign_best.pth` | Components de segmentació semàntica FV |
| `owlv2` | [google/owlv2-base-patch16-ensemble](https://huggingface.co/google/owlv2-base-patch16-ensemble) | Evidència amb prompts textuals |
| `groundingdino` | [IDEA-Research/grounding-dino-tiny](https://huggingface.co/IDEA-Research/grounding-dino-tiny) | Evidència amb caixes textuals |
| `yoloworld` | [YOLO-World, distribució Ultralytics](https://docs.ultralytics.com/models/yolo-world/), `yolov8s-worldv2.pt` | Evidència amb prompts textuals |
| `omdet` | [omlab/omdet-turbo-swin-tiny-hf](https://huggingface.co/omlab/omdet-turbo-swin-tiny-hf) | Evidència de vocabulari obert |
| `sam2` | [SAM 2.1, distribució Ultralytics](https://docs.ultralytics.com/models/sam-2/), `sam2.1_t.pt` | Segmenta prompts geomètrics sense màscara nativa |
| `sam3` | [facebook/sam3](https://huggingface.co/facebook/sam3) | Candidat, no executable encara |

`ready` significa que hi ha un adaptador implementat. No significa que els
pesos estiguen descarregats, que siguen precisos per al territori o que càpiguen
en una GPU concreta. `resources.measurements: null` significa pendent de mesurar.
Les llicències registrades són les declaracions de l'editor dels pesos; la
fitxa diferencia aquests pesos de la biblioteca que executa la inferència.

SolarSeg és un àlies del projecte per a un checkpoint extern de YOLOv8s-seg.
La fitxa de finloop enllaça el conjunt de panells de Roboflow emprat per
entrenar-lo. Mantindre l'àlies preserva el lineage dels runs existents. No
disposem d'una mesura local de precisió atribuïble només a aquest nom.

## Afegir un model

Cada fitxa declara:

- `module`: identificador estable igual que el directori.
- `catalog`: tipus, ordre de visualització i estat `ready` o `planned`.
- `adapter`: implementació d'arquitectura. És codi executable conegut, no un
  import Python arbitrari indicat pel YAML.
- `model_name`, `model_revision`, `weights_file`: origen, revisió i fitxer dels
  pesos. Els checkpoints Hugging Face actuals executables fixen un commit.
- `provenance`: editor, model card, codi original, arquitectura, classes o
  vocabulari obert, dades d'entrenament conegudes i limitacions.
- `download`: proveïdor de descàrrega i accés restringit quan siga aplicable.
- `resources`: dispositius admesos per l'adaptador, entorn requerit i mesures.
- `project_model`, per als detectors: rols, màscares natives, condicionament
  textual, perfil físic del retall, preprocessament i paràmetres configurables.

Per reutilitzar una arquitectura existent es pot copiar una fitxa, canviar-ne
l'identificador i els pesos i descriure el nou domini. Per exemple, un
checkpoint de segmentació YOLO d'aparcaments de bicicletes pot usar
`hf_ultralytics_segmentation`. La fitxa ha de reflectir les classes i la
resolució amb què s'ha entrenat; no basta canviar-li el nom. Cal provar la
càrrega, les dimensions, les coordenades i el rol abans d'usar-lo en producció.
Una arquitectura nova requereix un adaptador que emeta `RawDetection` amb
caixes, scores, etiquetes i màscares opcionals, i tests de conversió espacial.

Els paràmetres generals viuen a la fitxa; els overrides experimentals són a
`pipeline.model_settings`. El vocabulari de tasca viu a `pipeline.vocabulary`:

```yaml
vocabulary:
  positive_labels:
    - bicycle parking rack
    - parked bicycles
  negative_labels:
    - fence
    - railing
```

Això reutilitza els pesos zero-shot; no garanteix que resolguen objectes que
ocupen pocs píxels. En la pipeline actual aquests models aporten evidència a
propostes especialitzades. Els projectes nous comencen sense models seleccionats
i sense vocabulari de classe. El preset FV antic només és un fallback de
compatibilitat per a configuracions que no declaraven vocabulari, a
`res/catalogs/task-defaults.yaml`.

La web llig el mateix registre i mostra l'enllaç de procedència i el checkpoint.
**Models i vocabularis** de Campanyes obri el catàleg global i permet
descarregar la fitxa YAML de cada model. **Afig una definició de model** registra
una fitxa YAML nova en un servidor amb permís d’escriptura al directori
`modules/`; les fitxes existents s’editen al servidor. Després de registrar una
fitxa, torna a obrir **Eixides** i selecciona el model al pla. **Preset del
catàleg** incorpora termes a una eixida només quan ho demanes.
`make models` llista també candidats; `make model MODEL=nom` imprimeix la fitxa.
Cada `run.yaml` i les metadades del GeoPackage conserven una instantània del
registre seleccionat a `model_registry`, junt amb paràmetres i vocabulari.

## SAM 3: candidat per a una calada directa

[SAM 3 de Meta](https://github.com/facebookresearch/sam3) combina detecció i
segmentació per conceptes textuals i exemples visuals. Aquesta via no necessita
un GroundingDINO extern per produir les instàncies. Això és diferent de la via
actual de propostes especialitzades més evidència i segmentació geomètrica.

La fitxa `modules/sam3/config.yaml` és `planned`: no apareix als selectors
executables. El paquet oficial demana Python ≥3.12, PyTorch ≥2.7 i CUDA ≥12.6;
l'entorn actual parteix de PyTorch 2.4.1/CUDA 12.4 i fixa Transformers 4.46.3.
Cal preparar un entorn separat i validar-ne les dependències abans d'activar-lo.
Els [pesos oficials](https://huggingface.co/facebook/sam3) requereixen accés
concedit i autenticació. La revisió es fixarà després d'escollir el checkpoint.

L'adaptador pendent ha de rebre text i, quan pertoque, prompts geomètrics;
emetre caixes i màscares natives; definir el tractament de confusors; i
conservar el mateix lineage, consolidació i revisió. Cal provar-lo sobre els
contexts i les resolucions del projecte; els resultats publicats per Meta no
són una avaluació de les nostres ortofotos.

## Comparar precisió i recursos

```bash
make compare-models PROJECT=tarragona MODELS="solarseg agademer owlv2" \
  COUNT=5 RUN_ID=models-5 DEVICE=cuda SERVICE=segmentation
```

`pipeline.model_comparison.output_dir` configura el destí; per defecte és
`sandbox/model-comparisons`. `models` dins d'aquesta secció configura la llista
per defecte; si s'omet, s'usen els models del projecte. Cada generador de
propostes s'executa independentment. Cada model d'evidència s'executa amb els
generadors de propostes configurats al projecte. No hi ha una base SolarSeg
implícita. Totes les variants construeixen `RunSpec` i executen `run_project()`.

`comparison.yaml` i `comparison.csv` registren estat, recomptes i duració. Les
variants tenen configuració efectiva pròpia i `runs/<model>/` amb `run.yaml`,
`review.gpkg`, diagnòstics i hardware. No s'alteren la configuració ni el
resultat de producció. Un identificador de comparació existent es rebutja.
El resum antic per grups FV es reemplaça per aquests runs canònics.

Per escollir models de manera defensable:

1. Fixar imatgeria, GSD, territoris, FIDs o mostra aleatòria, context geomètric
   i protocol de referència. Separar casos per calibrar i casos per avaluar.
2. Anotar objectes i contorns de referència dins dels contexts. Les llavors
   només dirigeixen la cerca: no permeten comptar falsos positius ni absències.
3. Avaluar precisió, recall i IoU amb correspondències i llindars declarats.
   Els recomptes, l'acord entre models i l'acceptació humana no són per si sols
   estimadors d'aquestes mètriques.
4. Registrar versió de pesos, prompts, paràmetres, càrrega en fred o calent,
   dispositiu, temps per etapa i memòria CPU/GPU. La duració del run inclou
   preparació i QA; el temps del model inclou la càrrega. La memòria màxima
   de procés en una comparació seqüencial pot acumular màxims anteriors: per
   comparar pics independents cal executar variants en processos separats.
5. Revisar errors per objecte, mida i tipus de paisatge, i escollir el compromís
   entre cobertura, qualitat de màscara i cost que necessita la tasca.

La suite ràpida comprova els contractes sense descarregar ni avaluar pesos.
Les proves d'inferència amb models reals són explícites i no s'han de confondre
amb els tests del codi o amb un benchmark de precisió.
