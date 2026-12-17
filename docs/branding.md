# Pantena · Salabret

![Family of geospatial tools](../res/brand/family.svg)

## El fil que els uneix

La **pantena** prepara i delimita l’espai; el **salabret** hi recull els
objectes. El DIEC descriu la pantena com un parany fix de pesca d’estanys i
llacunes, del qual es trau el peix amb salabres. Vegeu
[l’entrada a Optimot](https://aplicacions.llengua.gencat.cat/llc/AppJava/index.html?action=Principal&clickLink=detall&database=DIEC&idFont=98352&idHit=98352&method=detall&titol=pantena).

En el programari, Pantena prepara imatges i geometries del territori. Salabret
usa llavors com a pistes geomètriques, cobreix el context amb una xarxa de chips
i genera objectes que després es consoliden i revisen. Les parcel·les poden
adaptar el context a l’estructura del paisatge; no són les llavors ni les màscares.

## Visual proposal

La icona compacta de l'aplicació es genera des de `res/brand/salabret-dock.svg`
amb `make logos`. Els fils grisos corbats al fons del cèrcol passen per darrere
del peix; la bossa submergida conserva la malla blava al primer pla.

A l’aplicació, `salabret_review/static/palette.css` fixa els colors semàntics:
pinso marró per a les llavors (`#b47736`), blau d’aigua per a l’ortofoto
(`#4899bf`), blau profund per al context (`#355a87`) i daurat del peix per a
les màscares i els botons principals (`#edb353`). Les fotografies conserven el
seu RGB. Al mapa, el contorn continua indicant la confiança o la selecció;
els distintius de decisió mantenen forma, text i color propis.

The two editable SVG marks share a circular field of blue water, mesh, line
weights and palette. The hexagon is the physical enclosure inside
Pantena's water circle; it does not imply a hexagonal processing grid.
The symbols and paired preview contain no visible text. SVG titles and
descriptions retain accessible names.

- **Pantena:** a submerged hexagonal enclosure inside a circle of surrounding
  water, seen nearly from above. Both complete hexagonal rims and the exterior
  mesh fit inside the water circle, meeting its boundary without any cropping.
  Two perspective hexagons are connected by shallow planar mesh panels with
  straight strands and edges. The front gate has a visible hinged mesh leaf,
  a latch position and a dashed swing arc showing how it closes. Rear mesh is
  lighter to make the depth legible through the water. Both interior and
  exterior mesh are blue because the entire enclosure is submerged.
- **Salabret:** a pointed bag with approximately 85% of its mesh depicted below
  the water. The entire hoop remains green above the surface, with a narrow
  green mesh collar beneath it. The submerged interior and exterior mesh are
  blue. The split follows depth along the bag rather than a horizontal screen
  crop, so the hoop stays fully exposed. Hoop and straight handle remain
  parallel to the water plane; ripples indicate the water contact below them.
  The enlarged bag extends toward the bottom of the water circle. A longer
  handle projects radially from the near rim toward the viewer. A shaped neck
  continues the hoop into a tapered shaft, ending in a simple dark grip in the
  lower-right foreground. The complete handle remains inside the water circle.
- **Fish:** the same prominent silhouette, with a distinct tail, fin, gill and
  eye, points diagonally upward and to the right toward the food in both scenes.
  Both fish remain underwater,
  including the entire fish inside the landing net. It represents an object of
  interest; the software's seeds remain search hints, not fish or ground-truth
  labels.
  Salabret's fish is slightly enlarged to match the larger hoop and bag.
- **Bait:** small brown food pellets above and to the right of each fish's snout make the
  seed-as-bait metaphor visible. They represent the search hints that guide
  the software.

| Role | Color |
| --- | --- |
| Fish outlines and handle grip | `#12343b` |
| Hoop and mesh above water | `#338878` |
| Submerged mesh | `#5d93b1` |
| Water surface | `#dceef7` |
| Water ripples | `#72a8c8` |
| Circle, depth and underwater mesh | `#386b88` |
| Fish and handle shaft | `#e7b45c` |
| Bait pellets | `#b47736` |

Assets are `res/brand/pantena.svg`, `res/brand/salabret.svg`, and the paired
preview `res/brand/family.svg`. Both repositories include the set so their
README images work independently, including in a private checkout. These are
an initial brand proposal; no external icon library or raster generation is used.
Keep geometry and palette synchronized when changing the shared design.
