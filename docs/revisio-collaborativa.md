# Pla per a la revisió col·laborativa

## Abast i modes

Només es comparteix **Revisió**: captures, evidències publicades, tasques,
propostes, decisions i adjudicacions. Preparar una **Campanya** o **Calada**,
executar una **Eixida**, accedir a fitxers locals i exportar continuen al
workbench local de l’operador. La publicació és explícita i selecciona quines
calades i capes poden veure els col·laboradors.

| Mode | Font de veritat | Accés |
|---|---|---|
| Individual, web local o Tauri | GeoPackage local | Perfils locals de **Persones** |
| Equip a la mateixa xarxa o remot | Revisió en PostGIS, amb una única API | Comptes autenticats i membres per campanya |
| Tasques sense connexió, més endavant | Assignacions emeses pel servidor; retorn de propostes versionades | Paquets GeoPackage de treball, sense fusió directa de fitxers |

Tauri pot empaquetar el client i el servei local per al primer mode o obrir la
mateixa Revisió remota per al segon. No caldrà instal·lar PostGIS per a la
revisió individual.

## Capes d’arquitectura

- **Interfície i domini.** Reutilitzar l’editor, les operacions geomètriques,
  les polítiques de ronda i el vocabulari actual. El navegador no ha de triar
  la base de dades ni decidir permisos. El motor de segmentació i els formats
  d’eixida continuen al flux existent.
- **Servei de Revisió.** Extreure un contracte de persistència a partir de
  `ReviewService` i de les operacions de cues. Muntar en mode servidor només
  les rutes necessàries per revisar. Aturar al servidor les rutes de control
  del projecte, exportació, exploració de fitxers, catàleg no compartit i
  administració que no corresponguen al rol; ocultar pestanyes no és suficient.
- **Persistència.** Implementar el contracte amb GeoPackage i amb
  PostgreSQL/PostGIS. Distingir les capes d’evidència immutables de l’estat de
  revisió mutable. Indexar les geometries per a consultes espacials i conservar
  CRS, IDs, llavors, capes, fonts, versions, autoria i relacions de tall.
  Publicar WMS aprovats o còpies de les capes de consulta permeses; evitar que
  una petició de Revisió puga resoldre rutes arbitràries del disc local.

## Identitat i revisions

Els noms que ara es poden triar i els àlies com **Furtiu** són perfils locals,
no una autenticació remota. En mode servidor, vincular cada persona a un
identificador estable d’un proveïdor OIDC; el servidor resol l’actor a partir
de la sessió i comprova la pertinença a la campanya i l’assignació. El nom
visible es pot canviar sense alterar l’autoria històrica.

Separar els rols d’administració/publicació, revisió i adjudicació.
Oferir una cua repartida per lots o calades i reutilitzar la revisió
independent amb propostes i vots ocults als altres revisors mentre la ronda
està oberta. Afegir la validació posterior com una ronda sobre una versió
concreta, sense sobreescriure el vot original. En PostGIS, verificar versions
en tot el lot i escriure geometries, decisió i auditoria en una transacció;
en un conflicte, retornar `409` i conservar l’esborrany al client. Desfer
una decisió pròpia en mode servidor ha de respectar les versions, els rols
i si la ronda ja ha estat resolta.

## Fases de lliurament

1. **Frontera i pilot privat.** Crear un servei exposable només de Revisió amb
   Docker Compose i entrades Make, amb una còpia de prova de Tarragona i una
   única instància propietària del GeoPackage. Provar dues identitats i una
   adjudicació amb [Tailscale Serve](https://tailscale.com/kb/1312/serve)
   dins de la tailnet. Per al pilot es poden mapar les identitats de Serve a
   comptes de Salabret si el servei només rep trànsit del proxy de confiança.
   Si cal accés sense client Tailscale, [Funnel](https://tailscale.com/kb/1223/funnel)
   i [OpenTunnel](https://github.com/anomalyco/opentunnel) són alternatives
   de transport accessibles des d’Internet. Cap de les dues autentica per
   si sola els revisors de Salabret: activar la sessió OIDC i l’autorització
   abans d’exposar-les.
2. **PostGIS i importació.** Afegir serveis de Revisió, migracions i PostGIS al
   Compose del mode servidor. Importar des d’una còpia coherent del GeoPackage
   i comprovar IDs, geometries, versions, assignacions, propostes i recompte
   d’esdeveniments abans de publicar. Declarar una única font de veritat per
   campanya compartida. L’operador rep una instantània o resultats versionats
   per exportar en local.
3. **Prova en un servidor.** Reutilitzar el mateix Compose en un VPS, per
   exemple DigitalOcean, amb proxy HTTPS, secrets fora del repositori,
   volums persistents i PostGIS en una xarxa privada. Programar còpies fora
   del VPS i provar-ne la restauració; fixar objectius de recuperació abans
   de treballar amb dades de producció.
4. **Tauri i treball desconnectat.** Empaquetar el mode local i permetre que el
   mateix client entre a Revisió remota. Si cal revisió sense xarxa, emetre
   paquets assignats amb un identificador i una versió base; incorporar el
   retorn com a propostes i tramitar els conflictes al servidor.

El pilot es considera complet quan dos revisors poden treballar alhora, les
propostes i els vots independents mantenen la privadesa, un lot obsolet no
sobreescriu canvis, les rutes locals són inaccessibles al compte col·laborador
i una restauració recupera les mateixes captures, cues i auditories.
