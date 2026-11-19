# Comparació de validadors zero-shot

Aquest protocol compara OWLv2, GroundingDINO i YOLO-World sobre les mateixes
propostes de SolarSeg. Usa les primeres 10 llavors de la selecció aleatòria
reproduïble `fifty-random` (`random_seed: 20260823`), que són un prefix estable
del test de 50 casos i inclouen contexts cadastrals de mides diferents.

## Rols

- SolarSeg genera propostes i màscares natives. No és un model zero-shot.
- Cada validador rep exactament els mateixos retalls agrupats de SolarSeg.
- Les etiquetes FV són patrons regulars de panells o mòduls.
- Els confusors són ombres, cobertes fosques, lluernes, equips de climatització
  i aparcaments.
- Cap punt font es considera veritat terreny.

## Execució

```bash
docker compose run --rm segmentation \
  python -m salabret test compare-models \
  tests/repository/fifty-random/test.yaml \
  --count 10 \
  --model owlv2 \
  --model groundingdino \
  --model yoloworld \
  --device cuda \
  --run-id zero-shot-10
```

Per ampliar la mostra sense canviar els primers casos, usar `--count 25` i un
nou `--run-id`.

La comparació reutilitza els contexts i el cache de models del test canònic i
escriu a
`sandbox/repository-tests/fifty-random/model-comparisons/<run-id>/`:

- `comparison.yaml`: revisions, dispositiu real, temps i recomptes.
- `groups.csv`: decisió, scores FV/confusor i labels per grup i model.
- `groups.geojson`: els mateixos resultats amb geometria revisable.

## Interpretació

Els scores de models diferents no estan calibrats i no s'han de comparar com
si foren probabilitats. Un fals positiu només es pot afirmar després de revisar
el grup sobre ortofoto. La primera lectura útil és:

1. Comptar quants grups accepta cada validador.
2. Revisar els desacords i el confusor dominant.
3. Mesurar temps i dispositiu real, inclosos fallbacks a CPU.
4. No calcular precisió o recall fins disposar de decisions humanes.

## Resultat de 10 casos

La primera execució està resumida de forma versionada a
`results/zero-shot-10.yaml`. Sobre 232 propostes SolarSeg, 86 deteccions després
de NMS i 54 grups:

| Validador | Grups acceptats | Temps GPU | Lectura provisional |
|---|---:|---:|---|
| OWLv2 | 21/54 | 105,82 s | Comportament intermedi; mantindre com a validador de producció pendent de revisió humana. |
| GroundingDINO | 54/54 | 247,00 s | No discrimina: accepta tots els grups amb els llindars compartits i presenta risc alt de falsos positius. |
| YOLO-World | 1/54 | 7,12 s | Massa conservador amb aquests prompts i llindars; risc alt de falsos negatius. |

GroundingDINO s'ha executat amb un prompt per inferència. Amb un únic caption
combinat, el processor retornava fragments que mesclaven etiquetes positives i
confusors i el recompte no era interpretable. Encara cal revisar els 54 grups
sobre ortofoto abans d'anomenar cap detecció fals positiu o fals negatiu.

## Aparcaments

La repetició `owlv2-parking-10` va afegir `parking lot` i va executar només
OWLv2 sobre els mateixos 54 grups. Va conservar 21 acceptacions i no va canviar
cap score, label, ratio o decisió; l'aparcament no va ser el confusor dominant
en cap grup. El resultat es conserva a `results/owlv2-parking-10.yaml`.

No es justifica una altra bateria rutinària de GroundingDINO, YOLO-World o
OmDet-Turbo sense una hipòtesi nova. Aquesta comprovació sobre retalls agrupats
no avalua ni canvia l'ús actual d'OWLv2 com a evidència independent sobre el xip
complet.
