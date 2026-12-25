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
| Pilot privat amb equip reduït | Còpia GeoPackage, amb un únic procés de Revisió | Identitats Tailscale autoritzades per campanya |
| Equip a la mateixa xarxa o remot | API de Revisió; GeoPackage al pilot, PostGIS en la fase de concurrència | Comptes autenticats i membres per campanya |
| Tasques sense connexió, més endavant | Assignacions emeses pel servidor; retorn de propostes versionades | Paquets GeoPackage de treball, sense fusió directa de fitxers |

Tauri pot empaquetar el client i el servei local per al primer mode o obrir la
mateixa Revisió remota per al segon. No caldrà instal·lar PostGIS per a la
revisió individual.

## Connexió remota: mateix servei, accés privat o públic

El pilot usa una còpia de prova, amb un únic procés de Revisió que escriu
al GeoPackage. El workbench i el pilot escolten en punts d’accés separats:
Tailscale Serve apunta només al sòcol privat del pilot. La còpia conserva
els identificadors i la procedència. Si parteixes d’un resultat real,
revisa els atributs de les captures, llavors i ROI que compartiràs.
`make up` i `make review` són els fluxos locals actuals; no constitueixen
el mode autenticat per a col·laboradors.

### Perfils i comptes

En crear una **Campanya** amb rols, tria com a **Patró** qui la crea. Des
de **Persones** pots activar els rols en campanyes existents, afegir
**Pescadors**, canviar de Patró o suspendre un perfil sense perdre'n els
vots. `resources/people.yaml` conserva la persona creadora, els identificadors
estables i els rols. Els comptes de Tailscale es guarden fora del projecte i
cal vincular-los de nou en traslladar-lo a un altre ordinador.

L'escriptori privat obri la sessió del Patró actual i li permet gestionar tota
la campanya. Reserva el port local per a l'operador. La sessió de la pestanya
vincula les accions al perfil i deixa de servir si canvia el Patró. Per a ús
individual sense rols es mantenen els àlies locals.

El pilot autentica amb Tailscale i limita tothom, també el Patró, a **Revisió**.
La pertinença a la campanya i l'assignació de la captura són comprovacions
separades. En revisió **Creuada**, adjudicar és una tasca de la ronda que
només s'obri si cal resoldre un desacord. El rol de Patró no dona vots addicionals.

### Publicar una ronda amb Tailscale Serve

1. A **Campanyes → Pla de revisió**, configura l'estratègia i tria les
   persones. Fes una còpia coherent del `review.gpkg` en un directori privat
   de prova (`chmod 700`). Treballa sobre aquesta còpia durant el pilot.
2. Desa un `access.yaml` privat al mateix directori, fora de les campanyes.
   Indica l'identificador de la campanya i tria un port de Serve lliure:

   ```yaml
   origin: https://nom-del-node.example.ts.net:8443
   campaign: estudi
   collection: masks
   reviewers: {}
   ```

   En la configuració web local, indica la ruta absoluta o relativa al YAML
   web. Ha de ser accessible des de l'escriptori. Reinicia el servei local
   amb aquesta configuració.

   ```yaml
   review:
     pilots:
       estudi: ../pilot-estudi/access.yaml
   ```

   A **Persones**, emplena **Compte de Tailscale** només per a les persones
   autoritzades. **Desa els perfils** publica els rols i la vinculació de cada
   compte al seu `reviewer_id` dins d'`access.yaml`. Si actualitzes un pilot
   anterior, conserva els identificadors del GeoPackage i associa'ls
   explícitament als perfils abans d'enllaçar-lo. El nom visible no dona accés.

   Copia el catàleg WMS local a `reference_maps` i indica a `wms` el fons
   de referència (`url` HTTPS pública, `layer`, `label`, `year` i `attribution`).
   Usa `label` a l’arrel del fitxer per incloure la referència al títol de la
   campanya. El navegador consulta els WMS; el pilot no munta l’ortofoto
   d’inferència. Per publicar també totes les llavors de la font, incorpora'n
   els punts a la capa `source_seeds` del GeoPackage compartit.

3. Executa `make review-pilot PILOT_DIR=/ruta/al/pilot`. El contenidor només
   munta el directori del pilot i escolta a `review.sock`, sense port TCP.
   Amb permisos d’administració del node, publica el sòcol a la tailnet:

   ```sh
   sudo tailscale serve --bg --https=8443 unix:/ruta/al/pilot/review.sock
   ```

4. Obri l’origen HTTPS des d’un dispositiu autoritzat. **A estall** incorpora
   els perfils actius de la campanya al grup, mostra totes les captures i
   reserva feina automàticament. En les altres estratègies, el pilot admet
   només els participants de la ronda i els mostra la seua cua. Cada persona
   necessita accés a la tailnet i un compte propi vinculat a un perfil actiu.
   Buida el compte o desactiva el perfil a **Persones** per revocar l'accés:
   el canvi s’aplica a partir de la petició següent
   i conserva les seues assignacions, decisions i autoria. `reviewers: {}`
   revoca tothom. Els canvis d’origen, campanya, col·lecció o catàleg WMS es fan amb
   el pilot aturat i s’apliquen en arrancar-lo de nou.

L'actualització de perfils no fusiona els dos GeoPackage. Les decisions
remotes queden en la còpia publicada. El pilot accepta una sola col·lecció
i identitats provisionades explícitament.
La resta del workbench, l’exportació i l’administració no estan muntats a
la superfície exposada. Serve ha de ser privat: el pilot confia en la
identitat que Serve escriu al sòcol. En acabar, desactiva el port del pilot
amb `sudo tailscale serve --https=8443 off` i usa
`make review-pilot-down PILOT_DIR=/ruta/al/pilot`.

| Transport | Accés dels col·laboradors | Identitat de Revisió |
|---|---|---|
| [Tailscale Serve](https://tailscale.com/kb/1312/serve), recomanat per al pilot | HTTPS privat; els col·legues necessiten Tailscale i accés al servei segons la política de la tailnet | Mapar la identitat que envia Serve a un compte de Salabret i comprovar-ne els permisos a cada campanya |
| [OpenTunnel d’Anomaly](https://github.com/anomalyco/opentunnel) o [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) | URL pública, sense client Tailscale | Sessió de Salabret amb OIDC i autorització per campanya abans d’obrir l’URL |

Serve elimina les capçaleres d’identitat rebudes del navegador i les
substituïx per les de la tailnet. Acceptar-les només en el punt d’accés
connectat a Serve, sense accés directe per als col·laboradors, i vincular
`Tailscale-User-Login` a un compte intern autoritzat. Si falta la identitat
o el compte està revocat, denegar la petició. Funnel no aporta aquestes
capçaleres.
[OpenTunnel](https://github.com/anomalyco/opentunnel/blob/dev/docs/trust-boundary.md),
el transport que usa també [OpenCode](https://opencode.ai/docs/cli/web),
no aporta un compte de revisor. El servidor de Salabret no ha de donar
privilegis basant-se en l’URL, `Host`, les capçaleres del navegador ni el
fet que la connexió del túnel arribe des de loopback.

Un túnel des de l’ordinador de l’operador deixa de servir quan aquest
s’apaga. En traslladar la Revisió a un [Droplet](https://docs.digitalocean.com/products/droplets/),
es pot mantindre Serve per a l’accés privat o posar-hi un domini HTTPS amb
OIDC per a l’accés des del navegador. La base de dades queda a una xarxa
privada en tots dos casos. Allotjar només el relé al Droplet no traslladaria
la Revisió ni li donaria disponibilitat pròpia.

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
  FastAPI es manté com a entrada local i també pot servir el mode remot.
  Si el mode servidor adopta Django per a comptes i administració, ha de
  cridar les mateixes operacions de Revisió.
- **Persistència.** Implementar el contracte amb GeoPackage i amb
  PostgreSQL/PostGIS. Distingir les capes d’evidència immutables de l’estat de
  revisió mutable. Indexar les geometries per a consultes espacials i conservar
  CRS, IDs, llavors, capes, fonts, versions, autoria i relacions de tall.
  Publicar WMS aprovats o còpies de les capes de consulta permeses; evitar que
  una petició de Revisió puga resoldre rutes arbitràries del disc local.

## Identitat i revisions

Els noms que ara es poden triar i els àlies com **Furtiu** són perfils locals.
En mode servidor, les decisions fan referència a un compte intern. En
afegir OIDC, es vincula el compte a l’identificador estable del proveïdor
(`iss`, `sub`). El servidor resol l’actor a partir de la identitat autenticada
i comprova la pertinença a la campanya i l’assignació. Canviar el nom visible
o passar de Serve a OIDC conserva l’autoria històrica.

Separar els rols d’administració/publicació, revisió i adjudicació. La
col·lecció guarda l’estratègia: individual local, lots independents amb
una persona per captura, revisió creuada amb adjudicació, revisió
independent de tot l’equip o cua compartida **A estall**. El GeoPackage portable conserva les
assignacions, les propostes i les decisions; les credencials del servidor
es gestionen a banda. Els vots creuats són privats mentre la ronda està
oberta. Afegir la validació posterior com una ronda sobre una versió
concreta, sense sobreescriure el vot original. En PostGIS, verificar versions
en tot el lot i escriure geometries, decisió i auditoria en una transacció;
en un conflicte, retornar `409` i conservar l’esborrany al client. Desfer
una decisió pròpia en mode servidor ha de respectar les versions, els rols
i si la ronda ja ha estat resolta.

## Fases de lliurament

1. **Frontera i pilot privat.** Crear el mode de Revisió amb Docker Compose
   i objectius Make. Verificar primer en local que el servei només exposa
   rutes de Revisió i les dades publicades. Després, validar dues identitats
   de la tailnet, la revocació d’accés i l’assignació disjunta de lots.
2. **Comptes i permisos.** Estabilitzar el registre de membres, les altes i les
   revocacions per campanya mantenint el GeoPackage. Per a accés públic,
   integrar un proveïdor OIDC i comprovar els permisos i l’aïllament abans de
   publicar cap campanya.
3. **PostGIS i importació.** Afegir serveis de Revisió, migracions i PostGIS al
   Compose del mode servidor. Importar des d’una còpia coherent del GeoPackage
   i comprovar IDs, geometries, versions, assignacions, propostes i recompte
   d’esdeveniments abans de publicar. Declarar una única font de veritat per
   campanya compartida. Generar instantànies GeoPackage versionades,
   periòdiques i a demanda, per continuar en local. Verificar el trasllat
   en tots dos sentits abans de substituir l’emmagatzematge d’una campanya.
4. **Prova en un servidor.** Reutilitzar el mateix Compose en un VPS, per
   exemple DigitalOcean, amb proxy HTTPS, secrets fora del repositori,
   volums persistents i PostGIS en una xarxa privada. Programar còpies fora
   del VPS i provar-ne la restauració; fixar objectius de recuperació abans
   de treballar amb dades de producció.
5. **Tauri i treball desconnectat.** Empaquetar el mode local i permetre que el
   mateix client entre a Revisió remota. Si cal revisió sense xarxa, emetre
   paquets assignats amb un identificador i una versió base; incorporar el
   retorn com a propostes i tramitar els conflictes al servidor.

El pilot es considera complet quan dos revisors poden treballar alhora, les
propostes i els vots independents mantenen la privadesa, un lot obsolet no
sobreescriu canvis, les rutes locals són inaccessibles al compte col·laborador
i una restauració recupera les mateixes captures, cues i auditories. Abans
d’ampliar l’equip, comprovar també l’aïllament entre campanyes i que després
de revocar un compte es deneguen tant les lectures com les escriptures.
