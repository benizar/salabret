# Com s’organitza la interfície de Salabret

Fem servir **MVP per pantalla o panell**, de manera incremental. La vista conté
els camps i la disposició; el presentador escolta els gestos, demana dades i
actualitza la vista. No hi ha una segona implementació web de la selecció
geogràfica, de l’execució ni dels permisos: aquestes regles són al servidor.

| Peça | Exemple al repositori |
| --- | --- |
| Vista i estils del panell | `salabret_review/static/shell.html` i `workspace.css` (accions compartides); `salabret_web/static/panels/seed-selection.html` i `.css`; `execution.html` i `.css` |
| Presentació i interacció | `panels/sample.js` presenta la mostra; `region-picker.js` controla el mapa i `panels/wms-background.js` conserva l’encaix de les imatges; `panels/eligibility.mjs` descarta recomptes anteriors |
| Lògica sense DOM | `panels/bbox.mjs` interpreta el rectangle; `panels/device.mjs` decideix què presentar a partir de la capacitat del servidor |
| Model i API | `salabret_web/selection.py` compta amb `iter_seed_candidates()`; les rutes de FastAPI resolen la font del projecte |
| Marc compartit | `salabret_review/static/shell.html`, `workspace.css`, `workspace-docs.js` i `split-pane.js`; la revisió independent també els pot servir |
| Recursos | `workbench.svg` i `feather.svg` per als símbols compartits; `palette.css` per a llavors, ortofoto, context i màscares; cada paquet web té el seu `static/locales/ca.json` |

La biblioteca (`panels/project-library.*`) presenta les metadades i les seleccions que ja són al catàleg.
No obri les ortofotos ni recalcula una eixida per dibuixar una fila. `salabret_web/people.py` llig noms per a
suggeriments i separa l’equip desat dels participants; no retorna decisions ni assigna permisos de revisió.

Els controls de navegació i les cintes laterals passen a icones en finestres estretes.
Les descripcions continuen disponibles en passar-hi el punter i per al lector de pantalla.
Revisió ajusta les seues barres a l’amplada del mapa, independentment de l’amplada total de la finestra.

El selector d’ortofota de Revisió ofereix el raster local que consta al resultat si encara
està accessible sota una arrel d’entrada aprovada. La selecció de regió a **Eixides** ofereix
l’ortofoto local de la campanya. El servidor només llig la finestra visible i, en vistes molt
amples, cal acostar-se o triar un WMS de referència. El fons del visor no modifica la font
d’inferència ni l’ortofoto registrada al resultat.

En vista partida, el detall editable queda a la dreta, amb els controls de
revisió i els tiradors. L’esquerra mostra els contorns originals importats,
també després de desar o acceptar una edició. Si es parteix una captura,
les peces comparteixen el mateix contorn original a l’esquerra. Les captures
creades durant la revisió només apareixen a la dreta.
Arrossega el separador central o ajusta’l amb les fletxes esquerra i dreta quan té el focus.
El navegador recorda l’amplada; un doble clic al separador recupera la proporció inicial.
Pots arrossegar qualsevol dels dos mapes; quan acabes el desplaçament,
tots dos mostren el mateix centre. El selector **Escala** fixa el zoom
relatiu: a 1× tenen la mateixa escala i a 4× l’esquerra mostra quatre
vegades més terreny per píxel. **Ortofoto** tria de manera independent el
mateix fons que a la dreta o un altre WMS del catàleg.

El rectangle roig de l’esquerra delimita la zona visible a la dreta i la
creu en marca el centre. Usa **Marques de calibratge**, davall de l’extrem
esquerre del menú d’**Escala** i **Ortofoto**, per mostrar-los o amagar-los. **Vista anterior**
recupera l’enquadrament anterior amb l’ortofoto de comparació que tingues triada.

La segona data ajuda a interpretar ombres, reflexos o parts tapades. Les cobertes
poden tindre un desplaçament aparent entre edicions; el contorn de la màscara
conserva les coordenades originals. Els canvis reals entre edicions s’han de
valorar respecte de la data del resultat:
veure una instal·lació en una imatge posterior no confirma que ja existira en
l’ortofoto de l’eixida.

En una revisió local sense rols, la icona de persona permet triar un nom amb suggeriments
de l’equip i dels operadors coneguts. Amb rols, la sessió indica el perfil actiu:
el **Patró** en local, o la persona autenticada en el pilot. En local pots tornar a **Eixides**: si has
obert un GeoPackage independent, es mostra la fitxa registrada en mode de consulta.
Per seleccionar diverses màscares, mantín **Ctrl** (o **⌘** al Mac) i fes clic en
cadascuna. Per seleccionar-ne una zona, mantín **Maj** i arrossega. També pots activar
els botons corresponents i fer els gestos sense mantindre les tecles.
**Descarta** obri la pestanya **Accions** i deixa la captura visible al
mapa. **Captura contaminada** és l’opció inicial: els errors del contorn
fan més fàcil refer-lo de zero que corregir-lo. **Captura incompleta** indica
que ja hem triat una altra captura més completa. **Digitalització inviable**
indica que no es pot traçar una màscara fiable a partir de la imatge. Usa
**Dubte** si encara cal verificar-la. Dins del formulari, **Retorn** confirma
el descart amb el motiu triat; **Esc** tanca el menú sense decidir res.
Per deixar de veure altres models durant la revisió, usa **Filtra per model de màscara**.
Canviar la selecció cancel·la el descart que estaves preparant.

A **Edició manual**, el lliscador simplifica el contorn quan el mous,
conservant les parts i els forats. Comença al nombre real de vèrtexs i, quan
tries una forma, mostra el recompte de la plantilla sense perdre el contorn
de referència que pots tornar a simplificar amb el lliscador. En revisió
individual, el mateix grup conté l’eina **Parteix la captura**.
El mínim apareix a l’esquerra del lliscador; a la dreta pots escriure el valor exacte.
En **Autoformes**, cada icona de les **Formes predefinides** previsualitza la seua
plantilla i **Forma màgica** tria la que millor encaixa. **Rectangle** usa el
rectangle orientat més menut que cobreix tot el contorn. La **Forma en L**
s’adapta als dos eixos del contorn; l’**Angle** manté els dos braços iguals.
També hi ha un **Hexàgon**, un **Triangle** i un **Trapezi rectangle** amb les
cantonades retallades, i un **Trapezi sobre rectangle** amb dos cantons de
90° a la base. Fora del rectangle envolvent, les plantilles mantenen l’àrea.
**Forma màgica** ajusta girs i simetries horitzontals i verticals de les
plantilles al contorn. Compara el solapament i la distància de Hausdorff
normalitzada, i previsualitza la forma més pròxima en la seua orientació.
El resultat es pot restaurar o desar com qualsevol altra edició.
A **Autoformes**, les envolupants es calculen a partir de la captura activa. La
convexa ompli els entrants del contorn; la còncava en pot conservar. El
resultat es pot simplificar amb el mateix lliscador.
**Transformacions** recorda en este navegador l’última opció d’**Edita**:
**Vèrtexs**, **Reescala i gira amb tiradors** o cap d’activada. **Vèrtexs** mostra els
punts editables i, si edites una sola captura, el tirador central per moure
la figura sencera. A la dreta, les simetries s’apliquen una vegada per clic.
En crear o editar, **Desfer** (`Ctrl+Z`, `⌘Z` al Mac) recupera
la previsualització anterior. **Forma original** (`Ctrl+Maj+Z`,
`⌘⇧Z` al Mac) restaura directament el contorn de partida. Fora de l’edició,
`Ctrl+Z` desfà l’última acció desada.
Es poden arrossegar els vèrtexs sense ajust automàtic a altres
punts, línies o contorns. **Cancel·la** (Esc) tanca l’edició sense desar.
En revisió individual la barra del mapa continua activa mentre edites.
**Accepta** (Retorn) desa el contorn i l’acceptació en un sol canvi. Si has
fet un tall, totes les peces queden acceptades. **Descarta** (Supr) i **Dubte**
(D) registren la decisió sobre el contorn vigent i descarten el provisional
quan confirmes. En tots tres casos continues amb la captura següent del
filtre. Si el filtre queda buit, pots canviar-lo sense eixir d’**Edita**.

Amb **Edita** actiu, pots afegir o llevar captures amb **Ctrl** (⌘ al Mac)
i clic, o amb **Selecció múltiple**. **Selecció en caixa** i **Maj** més
arrossegament seleccionen les captures dins de la caixa. En grup, les
**Autoformes** apliquen forma i marge per separat a cada captura; **Desfer**
recupera tot el grup en un pas. Vèrtexs, tiradors, simetries, simplificació,
talls i pilot automàtic queden desactivats fins que tornes a una sola captura.
**Desa i accepta geometries**, al capdamunt d’**Accions**, guarda els
contorns modificats del grup i accepta aquestes captures. Després, fes clic en una captura
per editar-la sola; si fas clic al fons, continues amb la captura activa.
També pots restaurar els contorns originals abans de canviar la selecció.

El botó **Desfés** de la barra recupera l’últim canvi desat de la col·lecció
i torna a la captura afectada encara que quede fora del filtre actual. En
edició, `Ctrl+Z` desfà els canvis provisionals del contorn, igual que
**Desfer** dins del panell.

Si intentes avançar amb un contorn provisional, l’avís et deixa **Continuar
editant** o **Passar sense desar**. Amb **No m’ho tornes a avisar**, els canvis
provisionals es descartaran en canviar de captura en aquest navegador. Per
conservar-los, accepta el contorn o desa la proposta abans d’avançar.
Torna a prémer **Edita** per acabar. Les capes `masks` i `proposal_masks` de l’eixida
conserven les geometries del model; `review_items` i `review_history` del
GeoPackage guarden l’estat de Revisió i les versions anteriors.
Els avisos apareixen sobre el mapa i desapareixen al cap de sis segons,
sense moure el panell ni bloquejar els clics.

La barra inferior indica si hi ha **canvis provisionals**, si els canvis
estan confirmats amb **capes SIG** o **WAL** pendents, o si està **tot desat**.
Els contorns provisionals es recuperen en recarregar la mateixa pestanya
mentre la versió de la captura no haja canviat. **Desa i accepta** confirma els contorns modificats o la
captura manual nova. En una ronda independent, **Desa la proposta** manté
separats la proposta geomètrica i el vot.

A **Campanyes → Pla de revisió**, tria una eixida amb resultats. Si has definit
rols, **Estratègia de revisió** mostra els perfils actius de **Persones** amb
el seu rol. Tria qui participarà i inicia la ronda. El **Patró** pot participar
i consultar totes les captures en local; només pot votar en les que li corresponen.
Si no participa, pot seguir la ronda en mode de consulta.

- **Individual repartida**: lots equilibrats en l’ordre espacial de les
  captures. Cada captura s’assigna a una persona, que pot resoldre els seus
  dubtes des del filtre **Marcades com a dubte**. **Accepta** incorpora
  l’última edició que haja desat per a la captura. Aquesta ronda revisa
  captures existents.
- **Creuada**: tres persones. Dues revisen cada captura per separat; la
  tercera només intervé si cal adjudicar. Els rols roten.
- **Independent de tot l’equip**: cada persona revisa totes les captures;
  la ronda es resol per majoria quan el grup acaba.
- **A estall**: tothom veu totes les captures i els pendents sobre el total.
  La revisió reserva captures automàticament en entrar i en acabar la feina
  assignada. Les captures que encara no et corresponen es poden consultar.
  Els dubtes es mantenen a la cua pròpia i les decisions anteriors es conserven.
  En avançar a la següent captura assignada, el panell i el pilot automàtic
  conserven l’autoforma triada i el marge.

El mode local sense ronda continua disponible. L’estratègia, les cues i
les decisions es guarden al `review.gpkg` i viatgen amb el paquet Salabret.

Les eines d’**Edita** i de creació són les mateixes en local i en les
revisions d’equip. L’estratègia determina qui pot decidir sobre una captura
existent. Les persones participants poden afegir captures noves ja
acceptades sense alterar els lots ni els vots de les captures existents.
Pots tornar a una captura que has revisat per corregir-ne el contorn o la
decisió. En les rondes d’equip, el canvi del teu vot es reavalua segons les
regles de la ronda, i els contorns alternatius es desen com a propostes fins
que es resolguen. Les revisions conserven les decisions prèvies a l’historial.

**Crea nova** comença amb un rectangle editable. **Dibuixa a mà** permet
traçar-la al mapa i **Retalla** conserva una peça del contorn provisional.
**Accepta** desa la captura nova ja validada i recupera l’edició anterior.

**Duplica** copia el contorn actiu, inclosos els ajustos provisionals. Fes
clic al mapa per situar el centre de la còpia. Amb `Ctrl+C` i `Ctrl+V` pots
enganxar-la tantes vegades com calga, movent el cursor entre còpies. Cada
còpia queda desada com a pendent de qui l’ha creada. L’original i les còpies
formen una selecció múltiple: una sola decisió s’aplica al grup. Si fas clic
en una de les captures, pots continuar editant-la sola i les altres pendents
passen al final de la cua. Els ajustos provisionals de les pendents es
conserven en aquesta pestanya. Les decisions prèvies es mantenen fins que
les rectifiques.

La màscara pren el color de la decisió del peix: verd per a l’acceptació,
blau per a l’edició o creació acceptada, roig per al descart i violeta per
al dubte. La selecció manté el contorn cian.

El servidor actualitza automàticament `review_items` i `review_history` i
intenta consolidar el WAL. **Sincronitza ara** força aquesta operació;
si un lector extern el manté ocupat, l’avís continua visible. El WAL forma
part de l’estat de SQLite: no esborres `-wal`, `-shm` ni `-journal`. Per
copiar un GeoPackage actiu, fes servir una còpia coherent de SQLite o tanca
tots els accessos després de sincronitzar-lo.

El filtre **Revisió** compta les captures carregades que coincideixen amb
els filtres de model i confiança. En revisió individual, el peix verd
identifica les acceptades sense edició i el blau, les creades o editades
manualment i acceptades.
Cada captura compta en una sola categoria. Els recomptes s’actualitzen en
desar o desfer una decisió.

El **Marge (px)** d’**Autoformes** s’aplica a **Forma màgica**, a les
plantilles i a les envolupants quan les tries, i també quan actua el robot.
El valor per defecte és **+1 píxel** d’ortofoto. Un marge positiu amplia
el contorn i un marge negatiu el redueix; amb **0** o si l’eixida no registra
la mida del píxel, s’aplica només la forma.

El robot a la primera fila activa el **Pilot automàtic d’edició**.
Mentre **Edita** està actiu, el pilot recorda l’última forma triada, siga
**Forma màgica**, una plantilla o una envolupant. Si encara no n’has triat
cap, usa **Forma màgica**. Només amb el pilot actiu es ressalta la forma
que té preparada. Quan selecciones una captura pendent sense editar,
el pilot previsualitza eixa forma amb el marge configurat.

En posar el punter sobre un control d’edició o enfocar-lo amb el teclat,
es mostra una ajuda breu. En mode fosc, el blau del logo marca la pestanya
activa i els controls seleccionats; el verd de la xarxa destaca accions
principals com **Accepta**.
Al mapa, les captures porten un peix amb el distintiu de revisió vora la
boca; les llavors de l’eixida es mostren com a grànuls de pinso.
El peix apunta a la llavor vinculada més pròxima segons la procedència
registrada. El distintiu es mou amb el peix i es manté dret. Les captures
sense una llavor vinculada conserven l’orientació habitual.
Les captures seleccionades tenen una vora blava i la icona activa es dibuixa
davant de les altres. En allunyar el mapa, les icones pròximes s’agrupen amb
un recompte: els grups de captures porten un peix sobre fons verd fosc i
els de llavors de l’eixida es mostren en marró. Les captures seleccionades
queden visibles per separat. Fes clic en un grup per acostar-hi el mapa i
tornar a veure les icones individuals.
En **Tota la vista**, la capa **Caixes de detecció** mostra les caixes
registrades a l’àrea visible, amb contorns discontinus sobre les màscares.

L’auditoria del GeoPackage registra les eines aplicades i l’ordre en què
s’han usat en cada edició desada. El **Quadern de pesca** conserva les accions
de la sessió. Per consultar les eines i combinacions més habituals, l’API
de Revisió ofereix `GET /api/workspaces/{workspace_id}/collections/{collection_id}/geometry-usage`;
el resum inclou recomptes, sense noms ni identificadors de captures.

En revisió individual, **Parteix la captura** afig un vèrtex visible amb cada
clic esquerre. Acaba la línia amb el clic dret, després de travessar el
contorn. Es previsualitzen les peces i en queda una de seleccionada. Pots
fer un altre tall de seguida o clicar una peça diferent abans de començar-lo.
Tots els talls es desen alhora com a captures separades. La
peça més gran conserva l’ID original; les altres tenen l’ID i la versió d’origen
registrats. Pots desfer el tall des de la captura original mentre les noves
peces no s’hagen revisat ni editat.

El catàleg és `res/catalogs/geometry-shapes.yaml`. Per afegir una forma,
declara `id`, `label` i `vertices` (parells `[x, y]`, sense repetir el primer
vèrtex). `fit: similarity` conserva les proporcions; `fit: bounds` adapta els
dos eixos a l’extensió orientada; `fit: envelope` usa el rectangle envolvent
orientat i requereix un rectangle amb costats paral·lels als eixos del catàleg.
Les icones i **Forma màgica** es basen en el mateix catàleg.
`upright: true` manté la base cap avall en aplicar manualment una plantilla
amb l’eix principal horitzontal.
`automatic: false` deixa la plantilla disponible per a crides explícites a
l’API i l’exclou dels botons i de la selecció automàtica.

**Crea nova** posa un rectangle horitzontal provisional al centre del mapa:
un quart de l’amplada visible i un dècim de l’altura, amb el costat curt
limitat en vistes estretes. Pots triar una plantilla a **Autoformes**.
**Forma màgica** està disponible quan edites una captura existent.
Tant en crear com en editar, arrossega el tirador central o usa les fletxes per
moure la captura. Les cantonades reescalen proporcionalment; el tirador del
mig de cada vora canvia només l’amplada o l’alçada segons els eixos orientats
del contorn, amb la vora oposada fixa. El tirador redó vora el centre gira
la figura i el marc alhora. **Vèrtexs** torna
a l’edició punt per punt; **Dibuixa a mà** permet substituir el rectangle per un contorn propi.
La captura provisional només passa al GeoPackage si la deses.

**Repesca a la vora del ROI.** Al final de l’eixida, Salabret revisa les
màscares segmentades que toquen la vora exterior del seu ROI o queden dins
del marge configurat. Si una captura interior del mateix model ja en cobreix
almenys el 80%, no fa cap inferència extra. En la resta de casos posa una
llavor derivada dins del fragment i prova un únic xip recentrat, amb la
mateixa ortofoto i el mateix model. Una caixa de detecció sense màscara o un
tall només a la vora interior d’un xip no activen esta repesca.

El contorn nou només passa a Revisió si cobreix almenys el 80% del fragment,
continua més enllà de l’antic ROI i queda lluny de la vora del xip nou. Si no
hi ha cobertura d’ortofoto o no apareix un contorn clar, es conserva el
fragment i se n’indica el motiu. La llegenda permet mostrar les **Llavors
derivades de repesca** i els **Fragments originals de vora**. El GeoPackage i
`run.yaml` conserven els identificadors i el resultat de cada intent. Les eixides
ja tancades no es reescriuen.

La configuració és `pipeline.segmentation.roi_retry`: `enabled` (`true` per
defecte), `edge_margin_px` (1 píxel natiu) i `minimum_fragment_coverage` (`0.8`).

**Continuacions entre xips.** Amb `pipeline.consolidation.chip_seams` actiu,
una màscara nativa suprimida pel filtre de duplicats pot completar una captura
del mateix model i classe dins de la mateixa finestra d’inferència. Les dues han de ser talls
complementaris, coincidir dins del solapament dels xips i ser l’única parella
possible. Salabret uneix només els contorns ja inferits i registra els dos
xips i la proposta suprimida com a fonts. No demana cap ortofoto ni inferència
addicional.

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
indica l’abast registrat en l’eixida i només mostra deltes amb polítiques de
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
   proposal_model` si es generen diversos models en una mateixa eixida).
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

En clicar una màscara, s’actualitzen **Metadades** i la taula de la selecció
sota els controls del mapa, si està activada. Les màscares tenen prioritat
sobre les parcel·les: un clic fora de les màscares selecciona la parcel·la
visible que hi ha davall i en mostra la referència i l’àrea als mateixos llocs.
Les parcel·les no es poden editar ni acceptar des de Revisió. Les capes
d’evidència no obrin finestres emergents.
Per a les màscares, **Metadades** mostra els xips d’origen i els apartats
plegables amb els models, el consens i els camps tècnics.

**Capes i llegenda → Fons del mapa** tria l’ortofoto base. El visor obri el
raster local si està disponible. Si tarda a carregar, pots triar el WMS del
mateix any. El mapa esquerre comparteix el fons base mentre el seu selector
**Ortofoto** indique **Mateixa ortofoto**.
Els WMS propis del projecte es declaren a `projects/<slug>/resources/reference-maps.yaml`
amb la mateixa llista `reference_maps` que al fitxer de servidor `salabret-web.yaml`.
Cada entrada declara `label`, `url`, `layer` i `attribution`; indica també `provider`,
`product` i `year` per identificar l’edició. El catàleg del projecte complementa
el del servidor i preval quan coincideixen `url` i `layer`. El servidor pot carregar
catàlegs compartits amb `reference_map_catalogs`, com `res/maps/icgc-orto-wms.yaml`:
edicions RGB i infraroig territorials i locals, vols de costa i imatges de temporals
i riuades. Les capes locals i temàtiques només cobreixen els àmbits publicats.
Amb un projecte desat, **Recursos del mapa** mostra una taula dels serveis
web amb l’edició, la capa, l’enllaç i si cada entrada ve del projecte o del
servidor. També permet afegir un WMS sense modificar les calades executades.
La cerca de dalt filtra les capes per any, nom o tipus, per exemple `2024 IRC`.
Per substituir el catàleg compartit o combinar-lo amb un de propi, posa els
fitxers YAML que vols carregar a `reference_map_catalogs`. Si només vols afegir
capes a un projecte, usa el botó **+** de la finestra.
Els WMS d’aquesta taula són per al visor; les fonts locals d’anàlisi continuen a
**Campanyes → Fonts de la campanya**.

La llegenda separa les calades (ROI, contorn groc amb vora fosca), els xips del
model (contorn blanc discontinu), les llavors preparades i les llavors de la font completa.
Les caselles de grup amaguen **Revisió**, **Cobertura**, **Entorn** o
**Resultats dels models** sense canviar les capes marcades dins del grup.
En reactivar un grup reapareixen les capes que tenia marcades.
Amb una captura activa, **Abast de les capes d’origen** filtra per tota la vista,
pels elements vinculats a la captura o per la resta.
Un ROI és tot el retall preparat per a una zona; un xip és un tros que s’ha passat al
model. **Enquadra tota la cobertura de l’eixida** inclou les calades i xips sense màscares
a la cua. Les capes de cobertura i les de propostes i màscares finals es consulten per
rectangle de vista. Els runs nous desen els ROI com a capa espacial en `review.gpkg`;
els antics els recuperen dels límits del retall registrats al mateix fitxer.

Salabret compara els fragments de vora de la mateixa calada, model i classe
dins la zona que han vist els dos xips, també quan estan desplaçats en dos eixos.
Si aporten parts complementàries amb una correspondència inequívoca dins
del xip veí, n’uneix els contorns sense omplir buits. Si
un contorn més complet explica el fragment tal com es veu retallat al seu xip,
es conserva el contorn més complet i es registra el fragment com a evidència.
**Metadades** mostra el tractament i els xips d’origen. Es pot ajustar amb
`pipeline.consolidation.chip_seams`: `enabled`, `minimum_overlap_iou` (0,8),
`minimum_visible_iou` (0,75) i `edge_margin_px` (6 píxels per defecte).

En crear una **Campanya**, activa **Defineix el Patró i els Pescadors** per
identificar la persona que la crea com a **Patró**. Les altres persones són
**Pescadors**. També pots activar els rols des de **Persones** en una campanya
existent. Sense rols pots continuar treballant amb un àlies o com a **Furtiu**
(operador anònim). La sessió es manté entre les fases d’una pestanya.

En local, **Persones** permet al Patró afegir perfils, canviar noms, passar el
comandament i desactivar participants, fins i tot amb les fonts bloquejades.
Cal un únic Patró actiu. Els canvis conserven qui va crear la campanya i les
autories anteriors. Acaba de desar o cancel·la l’edició abans de canviar el Patró.
**Clona sense calades** copia els rols actius en una campanya independent:
el Patró actual n'és el creador i els perfils reben identificadors nous. Per a
traslladar la mateixa campanya amb els seus identificadors, exporta el paquet.

Si hi ha un [pilot privat configurat](revisio-collaborativa.md), **Persones**
mostra l’enllaç a la còpia compartida i el camp **Compte de Tailscale**.
Un perfil sense compte no té accés remot. En remot, tant el Patró com els
Pescadors tenen accés exclusivament a **Revisió**.

El bloc
**Quadern de pesca** obri **Historial** i **Empremtes** al panell d’**Accions**:
consulta l’activitat a demanda i verifica les empremtes d’un pla.
**Persones**, **Ajuda** i **Quant a** comparteixen el panell **Accions** amb els
formularis breus de la vista. En Revisió és la tercera pestanya. Les finestres
amb contingut més extens, com **Recursos del mapa**, tenen una vista pròpia.

Pantena prepara el **calador** (àmbit i fonts d’entrada). A Salabret, una
**campanya** (projecte) agrupa **eixides** (execucions) amb un objectiu i unes
fonts compartides. En cada eixida, les **llavors** (punts de cerca) orienten
les **calades** (finestres ROI); els models llegeixen els xips i proposen
**captures** (màscares). Les adreces `?project=…&calada=…`, el CLI i els
paquets desats continuen sent compatibles.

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
