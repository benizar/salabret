# Abast i criteris de nom

## Organització

L'organització té un abast ampli: estudiar models d'implantació d'energies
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
La metàfora és fer una calada: situar una llavor i recollir les màscares que
els models proposen al seu entorn. El salabret permet una icona senzilla de
xarxa i mànec, sense vincular el projecte a la fotovoltaica ni a un model.
El subtítol és «Segmentació geoespacial guiada per llavors».

El CLI és `python -m salabret`, amb paquets `salabret_pipeline`,
`salabret_masks`, `salabret_review` i `salabret_web`. La configuració del servidor
és `salabret-web.yaml`. El nom no implica disponibilitat verificada a PyPI,
dominis o marques. Els formats de dades i les decisions de revisió persistides
es mantenen independents del nom dels paquets Python.

El repositori Salabret comença amb un historial nou i és independent de la
xarxa de forks. Es conserven els avisos i les llicències dels components de
tercers inclosos en el codi.
