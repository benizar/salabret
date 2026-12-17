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
