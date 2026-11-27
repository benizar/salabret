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
weights, typography and palette. The hexagon is the physical enclosure inside
Pantena's water circle; it does not imply a hexagonal processing grid.
Wordmarks share a baseline below the drawings.

- **Pantena:** a submerged hexagonal enclosure inside a circle of surrounding
  water, seen nearly from above so its rim approaches the circular boundary.
  Two perspective hexagons are connected by shallow planar mesh panels with
  straight strands and edges. The front gate has a visible hinged mesh leaf,
  a latch position and a dashed swing arc showing how it closes. Rear mesh is
  lighter to make the depth legible through the water.
- **Salabret:** a pointed net emerging through the water surface. Its hoop
  and straight handle are parallel to the water plane, with a more overhead
  view and a wider opening to expose the catch. Inner and outer mesh remain
  visible. Ripples and droplets mark the passage through the surface, with a
  translucent blue wash over the submerged tip.
- **Fish:** the same prominent silhouette, with a distinct tail, fin, gill and
  eye, swims inside the enclosure and is caught in the landing net. It represents an
  object of interest; the software's seeds remain search hints, not fish or
  ground-truth labels.

| Role | Color |
| --- | --- |
| Type, hoop and enclosure rim | `#12343b` |
| Mesh and landscape | `#338878` |
| Water surface | `#dceef7` |
| Water ripples | `#72a8c8` |
| Circle, depth and underwater mesh | `#386b88` |
| Fish and handle grip | `#e7b45c` |

Assets are `res/brand/pantena.svg`, `res/brand/salabret.svg`, and the paired
preview `res/brand/family.svg`. Both repositories include the set so their
README images work independently, including in a private checkout. These are
an initial brand proposal; no external icon library or raster generation is used.
Keep geometry and palette synchronized when changing the shared design.
