# Com s’organitza la interfície de Salabret

Fem servir **MVP per pantalla o panell**, de manera incremental. La vista conté
els camps i la disposició; el presentador escolta els gestos, demana dades i
actualitza la vista. No hi ha una segona implementació web de la selecció
geogràfica, de l’execució ni dels permisos: aquestes regles són al servidor.

| Peça | Exemple al repositori |
| --- | --- |
| Vista i estils del panell | `salabret_web/static/panels/project-team.html` i `.css` (taula de membres); `seed-selection.html` i `.css`; `execution.html` i `.css` |
| Presentació i interacció | `panels/sample.js` presenta la mostra; `region-picker.js` controla el mapa i `panels/wms-background.js` conserva l’encaix de les imatges; `panels/eligibility.mjs` descarta recomptes anteriors |
| Lògica sense DOM | `panels/bbox.mjs` interpreta el rectangle; `panels/device.mjs` decideix què presentar a partir de la capacitat del servidor |
| Model i API | `salabret_web/selection.py` compta amb `iter_seed_candidates()`; les rutes de FastAPI resolen la font del projecte |
| Marc compartit | `salabret_review/static/shell.html`, `workspace.css`, `workspace-docs.js` i `split-pane.js`; la revisió independent també els pot servir |
| Recursos | `workbench.svg` i `feather.svg` per als símbols compartits; `palette.css` per a llavors, ortofoto, context i màscares; cada paquet web té el seu `static/locales/ca.json` |

La biblioteca (`panels/project-library.*`) presenta les metadades i les seleccions que ja són al catàleg.
No obri les ortofotos ni recalcula una calada per dibuixar una fila. `salabret_web/people.py` llig noms per a
suggeriments i separa l’equip desat dels participants; no retorna decisions ni assigna permisos de revisió.

Els controls de navegació i les cintes laterals passen a icones en finestres estretes.
Les descripcions continuen disponibles en passar-hi el punter i per al lector de pantalla.
Revisió ajusta les seues barres a l’amplada del mapa, independentment de l’amplada total de la finestra.

El selector d’ortofota de Revisió ofereix el raster local que consta al resultat si encara
està accessible sota una arrel d’entrada aprovada. La selecció de regió a Calada ofereix
l’ortofoto local del projecte. El servidor només llig la finestra visible i, en vistes molt
amples, cal acostar-se o triar un WMS de referència. El fons del visor no modifica la font
d’inferència ni l’ortofoto registrada al resultat.

En vista partida, el detall queda a la dreta, amb els controls de revisió i la llegenda.
Arrossega el separador central o ajusta’l amb les fletxes esquerra i dreta quan té el focus.
El navegador recorda l’amplada; un doble clic al separador recupera la proporció inicial.
El context segueix el centre i el zoom del detall. El selector **Context** dins del
mapa fixa l’escala relativa: a 4× es mostra quatre vegades més terreny per píxel.

En la vista partida, tria **Escala** o **Temps** al mapa auxiliar. Amb **Escala**,
el mapa auxiliar mostra més context amb el factor seleccionat. Amb **Temps**,
mostra una altra edició amb el mateix centre i zoom que el mapa principal.
Tria-la en **Altra data**; el pilot de Tarragona inclou els WMS de l’ICGC
de 2020 a 2025. La comparació es tanca quan ixes de la
vista partida. La fletxa de **Vista anterior** continua recuperant
l’enquadrament anterior, independentment de la data triada.

La segona data ajuda a interpretar ombres, reflexos o parts tapades. Les cobertes
poden tindre un desplaçament aparent entre edicions; el contorn de la màscara
conserva les coordenades originals. Els canvis reals entre edicions s’han de
valorar respecte de la data del resultat:
veure una instal·lació en una imatge posterior no confirma que ja existira en
l’ortofoto de la calada.

La icona de persona obri el selector de revisor i permet afegir un nom amb suggeriments
de l’equip i dels operadors coneguts. Des de Revisió pots tornar a **Calada**: si has
obert un GeoPackage independent, es mostra la fitxa registrada en mode de consulta.
Per seleccionar diverses màscares, mantín **Ctrl** (o **⌘** al Mac) i fes clic en
cadascuna. Per seleccionar-ne una zona, mantín **Maj** i arrossega. També pots activar
els botons corresponents i fer els gestos sense mantindre les tecles.

Amb una sola màscara en edició, **Simplifica** redueix el contorn fins al màxim de
vèrtexs indicat, conservant les parts i els forats. Si eixe màxim no és viable,
es pot augmentar o usar **Rectangle d’àrea similar** per substituir el contorn per
un rectangle orientat. Es poden arrossegar els vèrtexs del resultat abans de
desar-lo. **Cancel·la l’edició** (Esc) recupera el contorn anterior.

En triar un model en el filtre de Revisió, **Omet les pendents d’aquest model**
descarta en bloc les màscares pendents atribuïdes només a eixe model i manté
les decisions ja registrades. En revisió independent aplica el descart a la cua
del revisor actiu, amb les regles de consens habituals. La revisió del resultat
es mostra com a completada quan no queden màscares ni propostes pendents.

**Anàlisi** i **Exportació** s’obrin amb una màscara acceptada per defecte
(`review.minimum_accepted_masks` en `salabret-web.yaml`). L’anàlisi indica el grau
de revisió; el GeoJSON inclou només les acceptades i manté la comprovació de
solapaments. La interfície usa la mateixa aparença fosca en totes les fases.

En **Anàlisi → Resum**, les barres compten les decisions una sola vegada per
màscara, segons el model que va originar el contorn representant. Les correccions
acceptades tenen un color propi. **Alternativa vàlida a la màscara triada** i
**Duplicada** conserven la candidata i el motiu del descart; es compten a banda
dels altres descarts si no tenen també un altre motiu. Els models omesos també
tenen una categoria pròpia. La geometria manual figura en una fila separada.
Quan la deduplicació és global, el model que perd el contorn representant no
apareix en eixe recompte, encara que haja detectat el mateix objecte. La vista
indica l’abast registrat en la calada i només mostra deltes amb polítiques de
deduplicació coincidents.

Els diagrames de caixa ofereixen IoU i Dice del contorn original respecte al
contorn final de la mateixa màscara acceptada després d’una edició. Cada parell
compta una vegada, encara que hi haja diverses edicions. L’àrea es mesura en el
CRS projectat de la col·lecció (o es passa a EPSG:6933 si el CRS és geogràfic).
`n` mostra els parells comparables sobre totes les acceptades amb edició del
model. L’IoU de caixes usa els grups de consens i té una unitat distinta: un
valor mitjà per grup amb més d’un model. Es poden consultar també les puntuacions
dels models, que poden usar escales diferents.

**Protocol per comparar models en un article.**

1. Defineix la unitat (panell, conjunt o instal·lació) i reserva zones
   geogràficament separades de les que uses per ajustar el mètode. Anota tots
   els objectes d’eixes zones sobre l’ortofoto, també les zones sense cap
   instal·lació, sense mostrar les prediccions a qui anota. Les llavors
   orienten la cerca: no compten com a anotacions.
2. Executa cada model sobre la mateixa cobertura i imatgeria, amb els pesos i
   els paràmetres fixats abans de l’avaluació. Arxiva les eixides abans de
   consolidar-les. Si una instal·lació ix repetida en xips de diverses llavors,
   aplica la mateixa regla de deduplicació **dins de cada model** abans de
   puntuar els resultats (àmbit `pipeline.consolidation.duplicates.scope:
   proposal_model` si es generen diversos models en una mateixa calada).
   No elimines una predicció perquè un altre model haja detectat el mateix
   objecte. Registra els llindars i quantes repeticions s’han eliminat.
3. Emparella prediccions i referències un a un **per model**, amb llindars d’IoU
   fixats prèviament. Informa de precisió, exhaustivitat i F1 a un punt
   d’operació; usa AP a llindars com 0,50 i 0,75 si disposes de puntuacions per
   ordenar les prediccions. Indica quants objectes i zones s’han avaluat. L’IoU
   entre parells emparellats descriu l’ajust del contorn; l’exhaustivitat també
   compta els objectes sense cap parell. Una predicció repetida que sobrevisca
   a la deduplicació i quede sense parell compta com a fals positiu. Si informes
   d’intervals d’incertesa, remostra per zona, no per xip ni per llavor.
4. Tria el contorn definitiu i consolida entre models després de l’avaluació
   individual. Si vols mesurar també l’aportació de la combinació, avalua el
   resultat combinat com un mètode separat sobre les mateixes referències, amb
   una regla de selecció fixada per endavant. Els descarts d’alternatives i l’IoU
   de les edicions són dades de revisió, no mesures de detecció.

En clicar una màscara, el resum del mapa mostra l’estat, la confiança i l’origen.
**Més detalls** porta a **Metadades**, que mostra les dades principals de la màscara.
Els apartats plegables contenen els models i el consens, els camps tècnics i la font
de l’ortofoto. **Metadades** mostra els xips d’origen enregistrats per a la màscara.
Els contorns dels xips i de les zones de revisió són referències visuals sense
finestres emergents en fer clic.

**Capes i llegenda → Fons dels mapes** permet triar l’ortofoto del detall i el WMS del
context de manera independent. El detall obri el raster local si està disponible; el
context en mode **Automàtic** usa `review.wms` si estava configurat, o el WMS del
catàleg amb el mateix `provider`, `product` i `year` que l’ortofoto de la calada.
Els WMS propis del projecte es declaren a `projects/<slug>/resources/reference-maps.yaml`
amb la mateixa llista `reference_maps` que al fitxer de servidor `salabret-web.yaml`.
Cada entrada declara `label`, `url`, `layer` i `attribution`; indica també `provider`,
`product` i `year` per identificar l’edició. El catàleg del projecte complementa
el del servidor i preval quan coincideixen `url` i `layer`. Editar-lo i recarregar
la pàgina actualitza les opcions sense modificar les calades executades.
Les etiquetes segueixen l’ordre **proveïdor · edició · accés · producte**, amb
**Local (Pantena)** per als rasters catalogats en un paquet de Pantena i **WMS**
per als serveis remots.
Si no hi ha una coincidència única, usa el fons del detall. Es pot canviar la preferència
del navegador també des de **Recursos del mapa** a Projecte i dades.

La llegenda separa les zones de revisió (ROI, contorn groc amb vora fosca), els xips del
model (contorn blanc discontinu), les llavors preparades i les llavors de la font completa.
Un ROI és tot el retall preparat per a una zona; un xip és un tros que s’ha passat al
model. **Enquadra tota la cobertura de la calada** inclou les zones i xips sense màscares
a la cua. Les capes de cobertura i les de propostes i màscares finals es consulten per
rectangle de vista. Els runs nous desen els ROI com a capa espacial en `review.gpkg`;
els antics els recuperen dels límits del retall registrats al mateix fitxer.

El bloc **Sessió i traçabilitat** (`panels/activity.*`) és fora del formulari del projecte: també funciona quan
les fonts ja són de lectura. `project-session.js` comparteix la sessió entre les fases d’una pestanya. El panell
consulta l’activitat a demanda i permet verificar les empremtes d’un pla sense iniciar cap execució.

## On fer cada canvi

| Si canvies… | Punt d’entrada i responsabilitat |
| --- | --- |
| Fonts i configuració del pla | `segment.js` coordina les pantalles. `panels/spatial-picker.js` navega les arrels autoritzades; `source-metadata.js` prepara les metadades i `model-controls.js` presenta els perfils del catàleg. |
| Execució i galeria | `panels/run-options.js` llig i escriu les opcions del formulari; `execution-result.js` presenta progrés, registre i fitxa immutable. |
| Mapa i fitxa de revisió | `salabret_review/static/app.js` gestiona la sessió de treball. `map-layers.js` crea els mapes i les capes; `model-evidence.mjs` interpreta la procedència; `review-status.mjs` distingeix confiança automàtica i decisió humana; `mask-details.js` dibuixa la fitxa. |
| API de projectes | `salabret_web/projects.py` conserva el cicle de vida del projecte. A `project_services/` hi ha la conversió dels formularis, el catàleg, la lectura de resultats, les estimacions i la comprovació prèvia. |
| Preparació d’una llavor | `salabret_pipeline/preparation.py` coordina la preparació. `prep/seeds.py` selecciona; `windows.py` agrupa i calcula l’extensió; `rasters.py` materialitza el context i els xips; `parcels.py`, `buildings.py` i `context.py` resolen les capes vectorials. |
| Generació de fitxes HTML | `salabret_pipeline/qa/` conté les capes, anotacions, panells i figures. `gallery.py` incorpora el CSS i el visor JS al document HTML perquè continue funcionant fora de línia. `visualize.py` manté les importacions públiques. |
| Persistència de revisió | `GeoPackageReviewRepository` continua sent l’entrada del servei. `salabret_review/storage/` separa esquema i connexions, elements i historial, rondes, propostes geomètriques i cues. |
| Estadístiques i comparació | `salabret_web/statistics/` llig les evidències, les rondes i les mesures del run. `salabret_web/static/statistics/` les presenta per panell; `analysis.js` només selecciona l’espai de treball i coordina les peticions. |
| Inferència, recursos i eixides | `salabret_pipeline/detectors/` separa les famílies de model, la conversió de píxels i l’evidència contrastiva; `runtime/hardware.py` mesura recursos. `gis_outputs/` construeix les capes d’entrada, de propostes i d’instal·lacions i inicialitza la revisió. |
| Eines | `scripts/cli.py` registra els grups de `scripts/commands/`. El mòdul històric `modules/langsam/` separa configuració, tessel·lació, inferència i processament de peces. |

**Quan toques un panell:** conserva l’ordre de lectura al DOM i adapta la graella a
l’amplada del contingut, no a una resolució concreta de monitor. Un gest de mapa,
una consulta o un canvi de mida no són canvis al projecte. Separa’ls dels inputs
que marquen l’esborrany com a modificat. Ofereix una alternativa de teclat i un
nom accessible als controls; mostra càrrega, absència de dades i errors com a estats diferents.

**CSS i idiomes:** els estils de component són CSS natiu carregat amb `@import`,
amb variables per als colors i la disposició. No cal compilar SCSS per servir ni
empaquetar l’aplicació. Els mòduls nous s’importen explícitament. Les claus dels
missatges i els valors de l’API són independents: per exemple, `cuda` no es
tradueix dins el pla. El marc carrega el diccionari segons `html[lang]`, amb
reserva en català. La resta de textos dels formularis encara són en català;
trasllada’ls al diccionari del panell quan el modularitzes. Els catàlegs de models,
vocabularis i serveis continuen a YAML, fora de la vista.

**Verificació:** `make test` prova els contractes de l’API i la lògica sense DOM;
`make test-gui` prova el flux amb un servidor temporal, WMS local i Chromium. El
paquet inclou les plantilles, els mòduls, els estils i els diccionaris locals.
