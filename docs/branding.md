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

The two editable SVG marks share a flat-top hexagon, mesh, line weights,
typography and palette, with no inner hexagon border. Pantena projects the
whole hexagon as a water surface; Salabret retains an upright frame around the
tool. The hexagon is a family motif inspired by related package badges; it
does not imply a hexagonal processing grid. Wordmarks share a baseline below
the drawings.

- **Pantena:** the entire hexagon is seen in perspective as an enclosure of
  blue water. Loose mesh hangs below its lateral edges, with an open entrance
  and a visible water channel through the front edge.
- **Salabret:** an elliptical hoop seen obliquely from above, a bag tapering to
  a hanging point and a straight handle aligned with the hoop plane. The inner
  mesh is visible through the opening, while the outer mesh follows the bag
  toward its tip. Highlighted seeds sit inside it.

| Role | Color |
| --- | --- |
| Frame, type and outlines | `#12343b` |
| Mesh and landscape | `#338878` |
| Water surface | `#dceef7` |
| Water ripples | `#72a8c8` |
| Interior mesh seen through water | `#386b88` |
| Seeds and focus | `#e7b45c` |
| Badge background | `#f7f5ed` |

Assets are `res/brand/pantena.svg`, `res/brand/salabret.svg`, and the paired
preview `res/brand/family.svg`. Both repositories include the set so their
README images work independently, including in a private checkout. These are
an initial brand proposal; no external icon library or raster generation is used.
Keep geometry and palette synchronized when changing the shared design.
