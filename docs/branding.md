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

The two editable SVG marks use the same flat-top hexagonal frame, with a single
border, mesh, line weights, typography and palette. The hexagon is a family
badge, inspired by the idea of related package badges; it does not imply a
hexagonal processing grid.

- **Pantena:** the entire hexagon is the enclosure. A gap in its front edge
  forms the entrance, while net walls project beyond its back and right edges
  in perspective. A light grid fills the spatial extent, with highlighted seeds.
- **Salabret:** an elliptical hoop seen obliquely from above, a deep hanging
  mesh bag and a handle. Curved mesh strands follow the volume of the bag;
  highlighted seeds sit inside it.

| Role | Color |
| --- | --- |
| Frame, type and outlines | `#12343b` |
| Mesh and landscape | `#338878` |
| Seeds and focus | `#e7b45c` |
| Badge background | `#f7f5ed` |

Assets are `res/brand/pantena.svg`, `res/brand/salabret.svg`, and the paired
preview `res/brand/family.svg`. Both repositories include the set so their
README images work independently, including in a private checkout. These are
an initial brand proposal; no external icon library or raster generation is used.
Keep geometry and palette synchronized when changing the shared design.
