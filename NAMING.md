# Abast i criteris de nom

## Organització

Els repositoris són actualment al compte personal `benizar` de GitHub, no en
una organització. La visió d'una futura organització té un abast ampli:
estudiar models d'implantació d'energies
renovables a Tarragona i en territoris amb condicions comparables. El seu nom
hauria de descriure aquesta missió territorial i energètica, sense quedar lligat
a una tecnologia, un model d'IA o un tipus concret de dada.

## Repositori

La implementació actual transforma punts o llavors geogràfiques en màscares
fotovoltaiques consolidades, revisables i exportables. L'abast desitjat és aplicar
models de segmentació a partir de punts o geometries llavor, amb independència
de la classe segmentada. Ampliar els inputs a línies i polígons és un refactoring
pendent, no una capacitat que el CLI actual ja oferisca. El repositori no cobreix
l'anàlisi de polítiques, escenaris d'implantació, xarxa elèctrica o altres
tecnologies renovables.

El nom del repositori comunica la funció, no l'organització.
Els candidats s'han d'avaluar contra aquests criteris:

1. Fer explícit el pas de llavor o punt a màscara o inventari.
2. Evitar referències a una implementació concreta com SolarSeg, OWLv2 o SAM2.
3. Permetre reutilitzar consolidació i revisió amb inputs externs.
4. Ser curt i usable com a paquet Python, CLI i repositori.
5. No suggerir que el repositori cobreix tota la missió de l'organització.
6. Evitar confusió amb la revista GeoFocus i usar una grafia ASCII amb sonoritat
   catalana, adequada com a nom de paquet i ordre CLI.

## Salabret

El nom adoptat és **Salabret**, amb grafia de paquet i repositori `salabret`.
La metàfora prové del salabre de pesca. Les llavors fan d'esquer: són pistes
geomètriques per dirigir la cerca, no veritat terreny. La xarxa són els chips
que cobreixen un context. Les parcel·les ajuden a agrupar les llavors i ajustar
l'àrea d'aquesta calada a les unitats del paisatge, amb els marges i límits
configurats. Els models proposen objectes sobre aquestes imatges; segmentació,
consolidació i revisió decideixen què recollim.

Els retalls actuals són rectangulars; usar la parcel·la per definir-ne el
context no implica passar el seu polígon com una màscara al segmentador. La
fotovoltaica és el primer cas d'ús. Altres objectes i imatges de satèl·lit
requereixen fonts, resolucions, pesos o prompts adequats i validació pròpia.
El salabret permet una icona senzilla de xarxa i mànec, sense vincular el
projecte a la fotovoltaica ni a un model.
El subtítol és «Segmentació geoespacial guiada per llavors».

En la documentació, a la primera menció de cada guia o secció, escrivim el
terme de pesca amb l'equivalent tècnic entre parèntesis: **Pantena (preparació
del conjunt de dades)**, **Salabret (inferència guiada per llavors)** i **calada
(execució d'inferència, *run*)**. La tècnica manté el seu nom descriptiu:
«segmentació geoespacial guiada per llavors». Quan descrivim un adaptador,
usem el terme precís: per exemple, *segmentació d'instàncies* per a les màscares
natives de SolarSeg i *segmentació guiada per un prompt geomètric* quan SAM2
rep una caixa. Una llavor de cerca no és necessàriament un prompt que reba el model.

El CLI és `python -m salabret`, amb paquets `salabret_pipeline`,
`salabret_masks`, `salabret_review` i `salabret_web`. La configuració del servidor
és `salabret-web.yaml`. El nom no implica disponibilitat verificada a PyPI,
dominis o marques. Els formats de dades i les decisions de revisió persistides
es mantenen independents del nom dels paquets Python.

El repositori Salabret comença amb un historial nou i és independent de la
xarxa de forks. Es conserven els avisos i les llicències dels components de
tercers inclosos en el codi.

## Pantena

El repositori independent de preparació de datasets es diu **Pantena**:
[`benizar/pantena`](https://github.com/benizar/pantena), privat. El paquet Python,
el CLI intern i la imatge es diuen `pantena`. Salabret hi accedeix opcionalment
amb un checkout germà `../pantena`, configurable amb `ACQUISITION_DIR`.

La pantena és un parany fix de pesca del qual es trau el peix amb salabres.
La metàfora relaciona preparar l'espai i recollir-hi objectes, mantenint les
responsabilitats dels dos projectes separades. Les [icones de família](docs/branding.md)
comparteixen cercle d'aigua, malla, paleta i un peix recognoscible; el recinte
hexagonal identifica Pantena i el salabre en punta identifica Salabret.
