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
- **Salabret:** a pointed net kept almost entirely below the water surface. Its hoop
  and straight handle are parallel to the water plane, with a more overhead
  view and a wider opening to expose the catch. Inner and outer mesh remain
  visible. Only a small upper section above the water is green; inner mesh,
  outer mesh and hoop below the raised waterline are blue. The color boundary
  follows the same waterline as the translucent foreground wash and ripples.
- **Fish:** the same prominent silhouette, with a distinct tail, fin, gill and
  eye, points upward toward the food in both scenes. Both fish remain underwater,
  including the entire fish inside the landing net. It represents an object of
  interest; the software's seeds remain search hints, not fish or ground-truth
  labels.
- **Bait:** small brown food pellets above each fish's snout make the
  seed-as-bait metaphor visible. They represent the search hints that guide
  the software.

| Role | Color |
| --- | --- |
| Fish outlines and handle | `#12343b` |
| Hoop and mesh above water | `#338878` |
| Submerged mesh | `#5d93b1` |
| Water surface | `#dceef7` |
| Water ripples | `#72a8c8` |
| Circle, depth and underwater mesh | `#386b88` |
| Fish and handle grip | `#e7b45c` |
| Bait pellets | `#b47736` |

Assets are `res/brand/pantena.svg`, `res/brand/salabret.svg`, and the paired
preview `res/brand/family.svg`. Both repositories include the set so their
README images work independently, including in a private checkout. These are
an initial brand proposal; no external icon library or raster generation is used.
Keep geometry and palette synchronized when changing the shared design.
