/** Place a regular hexagon over the visible map, without saving any geometry. */
export function hexagonInView(L, map) {
  const {x: width, y: height} = map.getSize();
  const center = L.point(width / 2, height / 2);
  const radius = Math.min(height / 8, width / 4);
  return Array.from({length: 6}, (_, i) => {
    const angle = i * Math.PI / 3;
    return map.containerPointToLatLng(L.point(
      center.x + radius * Math.sin(angle), center.y - radius * Math.cos(angle),
    ));
  });
}

/** Project once per gesture so every drag is measured from the original contour. */
function mapVertices(latlngs, transform) {
  return latlngs.map(value => Array.isArray(value) ? mapVertices(value, transform) : transform(value));
}

export function geometryHandles(L, map, changed, modeChanged) {
  const group = L.layerGroup();
  map.createPane('geometryHandles').style.zIndex = '735';
  const frame = L.polyline([], {className: 'geometry-frame', interactive: false, pmIgnore: true}).addTo(group);
  const positions = ['nw', 'ne', 'se', 'sw'];
  let layer, gesture;
  let rotating = false;

  function boundsPoints() {
    const bounds = layer.getBounds();
    const nw = bounds.getNorthWest(), se = bounds.getSouthEast();
    const center = map.unproject(map.project(nw).add(map.project(se)).divideBy(2));
    return [nw, bounds.getNorthEast(), se, bounds.getSouthWest(), center];
  }

  function drawFrame(points, grabbed = -1) {
    frame.setLatLngs([...points.slice(0, 4), points[0]]);
    handles.forEach((marker, index) => {
      if (index !== grabbed) marker.setLatLng(points[index]);
    });
  }

  function begin(index) {
    const zoom = map.getZoom();
    const framePoints = boundsPoints().map(point => map.project(point, zoom));
    gesture = {
      zoom, framePoints,
      vertices: mapVertices(layer.getLatLngs(), point => map.project(point, zoom)),
      origin: index === 4 || rotating ? framePoints[4] : framePoints[(index + 2) % 4],
      start: framePoints[index],
    };
  }

  function drag(index, position) {
    const {zoom, vertices, framePoints, origin, start} = gesture;
    const cursor = map.project(position, zoom);
    const from = start.subtract(origin), to = cursor.subtract(origin);
    let transform;
    if (index === 4) {
      transform = point => point.add(to);
    } else if (rotating) {
      const angle = Math.atan2(to.y, to.x) - Math.atan2(from.y, from.x);
      const cos = Math.cos(angle), sin = Math.sin(angle);
      transform = point => {
        const {x, y} = point.subtract(origin);
        return origin.add(L.point(x * cos - y * sin, x * sin + y * cos));
      };
    } else {
      const factor = Math.max(.02, (from.x * to.x + from.y * to.y) / (from.x ** 2 + from.y ** 2));
      transform = point => origin.add(point.subtract(origin).multiplyBy(factor));
    }
    const move = point => map.unproject(transform(point), zoom);
    layer.setLatLngs(mapVertices(vertices, move));
    drawFrame(framePoints.map(move), index);
  }

  const handles = [...positions, 'center'].map((position, index) => {
    const marker = L.marker([0, 0], {
      draggable: true, keyboard: index === 4, pmIgnore: true, pane: 'geometryHandles',
      zIndexOffset: index === 4 ? 150 : 0,
      icon: L.divIcon({
        className: `geometry-handle geometry-handle-${position}`, iconSize: [21, 21],
        html: `<svg aria-hidden="true"><use href="/static/workbench.svg#${index === 4 ? 'move' : 'scale-corner'}"></use></svg>`,
      }),
    }).addTo(group);
    marker.on('dragstart', () => begin(index));
    marker.on('drag', () => { if (gesture) drag(index, marker.getLatLng()); });
    marker.on('dragend', () => {
      gesture = undefined;
      if (layer) {
        drawFrame(boundsPoints());
        changed(layer, index === 4 ? 'move' : rotating ? 'rotate' : 'scale');
      }
    });
    return marker;
  });

  function setRotationMode(value) {
    if (gesture) return;
    rotating = value;
    handles.forEach((marker, index) => {
      const element = marker.getElement();
      if (!element) return;
      const label = index === 4
        ? 'Arrossega o usa les fletxes per moure. Doble clic o Retorn per alternar escala i rotació.'
        : rotating ? 'Gira des de la cantonada' : 'Canvia la mida des de la cantonada';
      element.title = label;
      element.setAttribute('aria-label', label);
      element.classList.toggle('is-rotating', rotating);
      if (index !== 4) element.querySelector('use').setAttribute('href',
        `/static/workbench.svg#${rotating ? 'rotate' : 'scale-corner'}`);
    });
    modeChanged(rotating);
  }

  const center = handles[4];
  center.on('dblclick', event => {
    L.DomEvent.stop(event.originalEvent);
    setRotationMode(!rotating);
  });
  center.on('add', () => {
    center.getElement().addEventListener('keydown', event => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      L.DomEvent.stop(event);
      setRotationMode(!rotating);
    });
  });

  return {
    show(target) {
      layer = target;
      drawFrame(boundsPoints());
      group.addTo(map);
      setRotationMode(rotating);
    },
    hide() {
      map.removeLayer(group);
      layer = gesture = undefined;
    },
    nudge(offset, baseline) {
      if (!layer || gesture) return null;
      const zoom = map.getZoom();
      const move = point => map.unproject(map.project(point, zoom).add(offset), zoom);
      layer.setLatLngs(mapVertices(layer.getLatLngs(), move));
      drawFrame(boundsPoints());
      if (!baseline) return layer.toGeoJSON(false).geometry;
      // Move the baseline too so the slider can still recover vertices at the new location.
      const depth = baseline.type === 'MultiPolygon' ? 2 : 1;
      const original = L.GeoJSON.coordsToLatLngs(baseline.coordinates, depth);
      const coordinates = L.GeoJSON.latLngsToCoords(mapVertices(original, move), depth, true, false);
      return {...baseline, coordinates};
    },
    setRotationMode,
    get dragging() { return Boolean(gesture); },
  };
}
