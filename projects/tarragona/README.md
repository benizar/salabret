# Tarragona

El projecte canonic selecciona totes les files de la font provincial de
Tarragona. Els punts son llavors de cerca, no veritat terreny. Les ortofotos
ICGC es descarreguen en la cache global
`repository://sandbox/imagery-cache` i els pesos es comparteixen a
`repository://sandbox/models`.

La GUI mostra tres projectes:

- `vila-seca-5`: cinc llavors reproduibles amb SolarSeg, Agademer,
  DeepPVMapper i OWLv2.
- `vila-seca-25`: vint-i-cinc llavors reproduibles amb els mateixos models.
- `tarragona`: totes les llavors de la font provincial amb SolarSeg i OWLv2.

Els dos mostrejos de Vila-seca dedupliquen per model de proposta per conservar
les mascares comparables de cada arquitectura. El projecte provincial usa
SolarSeg com a proposta i OWLv2 com a evidencia.

Per a la revisio humana del consens, cada persona es registra amb el boto `+` del
selector **Revisor**. No cal activar cap workflow: tots els revisors reben totes
les instal·lacions i reprenen la seua cua independent. Les decisions dels altres
no es mostren fins que acaba la ronda. Les edicions i mascares noves es desen com
propostes atribuides; despres es consoliden en geometria canonica i nomes els
elements canviats tornen a una ronda curta de revalidacio. Analisi permet comparar
decisions, propostes i contribucions materialitzades per persona. La seleccio del
nom es traçabilitat local, no autenticacio.

Per operar les proves des de Make, les definicions municipals sota
`tests/vila-seca-5/` i `tests/vila-seca-25/` hereten la configuració del projecte
Tarragona i limiten explícitament el mostreig a Vila-seca. Usen els models del
projecte provincial; no són les configuracions comparatives de quatre models
`vila-seca-5` i `vila-seca-25` llistades més amunt.

```bash
make vila-seca-test SAMPLES=5
make vila-seca-test SAMPLES=25
make up
# Revisar en la web el resultat de prova corresponent.
make vila-seca-export SAMPLES=5
make down

# Executar les configuracions persistents comparatives o la provincial:
make mission PROJECT=vila-seca-5
make mission PROJECT=vila-seca-25
make mission PROJECT=tarragona
```
