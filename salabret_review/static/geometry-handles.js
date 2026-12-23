/** Center a horizontal rectangle sized to the visible map. */
export function rectangleInView(L, map) {
  const {x: width, y: height} = map.getSize();
  const center = L.point(width / 2, height / 2);
  const halfWidth = width / 8;
  const halfHeight = Math.min(height, width) / 20;
  return [
    [-halfWidth, -halfHeight], [halfWidth, -halfHeight],
    [halfWidth, halfHeight], [-halfWidth, halfHeight],
  ].map(offset => map.containerPointToLatLng(center.add(L.point(offset))));
}

/** Project once per gesture so every drag is measured from the original contour. */
function mapVertices(latlngs, transform) {
  return latlngs.map(value => Array.isArray(value) ? mapVertices(value, transform) : transform(value));
}

export function geometryHandles(L, map, {changed, modeChanged, moving}) {
  const group = L.layerGroup();
  map.createPane('geometryHandles').style.zIndex = '735';
  const frame = L.polyline([], {className: 'geometry-frame', interactive: false, pmIgnore: true}).addTo(group);
  const corners = ['nw', 'ne', 'se', 'sw'];
  const edgeAxes = {n: 'y', e: 'x', s: 'y', w: 'x'};
  const opposite = {nw: 'se', ne: 'sw', se: 'nw', sw: 'ne', n: 's', e: 'w', s: 'n', w: 'e'};
  let layer, gesture;
  let rotating = false;
  let centerOnly = false;

  function boundsPoints(zoom = map.getZoom()) {
    const bounds = layer.getBounds();
    const nw = map.project(bounds.getNorthWest(), zoom);
    const se = map.project(bounds.getSouthEast(), zoom);
    const center = nw.add(se).divideBy(2);
    return {
      nw, ne: L.point(se.x, nw.y), se, sw: L.point(nw.x, se.y), center,
      n: L.point(center.x, nw.y), e: L.point(se.x, center.y),
      s: L.point(center.x, se.y), w: L.point(nw.x, center.y),
    };
  }

  function drawFrame(points, toLatLng = point => map.unproject(point), grabbed) {
    if (!centerOnly) frame.setLatLngs([...corners, corners[0]].map(position => toLatLng(points[position])));
    for (const [position, marker] of handles) {
      if (position !== grabbed) marker.setLatLng(toLatLng(points[position]));
    }
  }

  function begin(handle) {
    if (handle === 'center') moving(layer, true);
    const zoom = map.getZoom();
    const framePoints = boundsPoints(zoom);
    gesture = {
      zoom, framePoints,
      vertices: mapVertices(layer.getLatLngs(), point => map.project(point, zoom)),
      origin: handle === 'center' || rotating ? framePoints.center : framePoints[opposite[handle]],
      start: framePoints[handle],
    };
  }

  function drag(handle, position) {
    const {zoom, vertices, framePoints, origin, start} = gesture;
    const cursor = map.project(position, zoom);
    const from = start.subtract(origin), to = cursor.subtract(origin);
    let transform;
    if (handle === 'center') {
      transform = point => point.add(to);
    } else if (rotating) {
      const angle = Math.atan2(to.y, to.x) - Math.atan2(from.y, from.x);
      const cos = Math.cos(angle), sin = Math.sin(angle);
      transform = point => {
        const {x, y} = point.subtract(origin);
        return origin.add(L.point(x * cos - y * sin, x * sin + y * cos));
      };
    } else {
      const axis = edgeAxes[handle];
      const factor = Math.max(.02, axis
        ? to[axis] / from[axis]
        : (from.x * to.x + from.y * to.y) / (from.x ** 2 + from.y ** 2));
      const scaleX = axis === 'y' ? 1 : factor;
      const scaleY = axis === 'x' ? 1 : factor;
      transform = point => L.point(
        origin.x + (point.x - origin.x) * scaleX,
        origin.y + (point.y - origin.y) * scaleY,
      );
    }
    const move = point => map.unproject(transform(point), zoom);
    layer.setLatLngs(mapVertices(vertices, move));
    drawFrame(framePoints, move, handle);
  }

  function iconPath(position) {
    const icon = position === 'center' ? 'move'
      : edgeAxes[position] ? 'scale-edge' : rotating ? 'rotate' : 'scale-corner';
    return `/static/workbench.svg#${icon}`;
  }

  const handles = new Map([...corners, ...Object.keys(edgeAxes), 'center'].map(position => {
    const center = position === 'center';
    const size = edgeAxes[position] ? 18 : 21;
    const marker = L.marker([0, 0], {
      draggable: true, keyboard: center, pmIgnore: true, pane: 'geometryHandles',
      zIndexOffset: center ? 150 : 0,
      icon: L.divIcon({
        className: `geometry-handle geometry-handle-${position}`, iconSize: [size, size],
        html: `<svg aria-hidden="true"><use href="${iconPath(position)}"></use></svg>`,
      }),
    }).addTo(group);
    marker.on('dragstart', () => begin(position));
    marker.on('drag', () => { if (gesture) drag(position, marker.getLatLng()); });
    marker.on('dragend', () => {
      gesture = undefined;
      if (layer) {
        drawFrame(boundsPoints());
        if (center) moving(layer, false);
        changed(layer, center ? 'move' : rotating ? 'rotate' : 'scale');
      }
    });
    return [position, marker];
  }));

  function updateHandleAppearance() {
    for (const [position, marker] of handles) {
      const element = marker.getElement();
      if (!element) continue;
      const axis = edgeAxes[position];
      const label = position === 'center'
        ? 'Arrossega o usa les fletxes per moure.'
          + (centerOnly ? '' : ' Doble clic o Retorn per alternar escala i rotació.')
        : axis ? `Canvia ${axis === 'x' ? 'l’amplada' : 'l’alçada'} des de la vora`
          : rotating ? 'Gira des de la cantonada' : 'Canvia la mida des de la cantonada';
      element.title = label;
      element.setAttribute('aria-label', label);
      element.hidden = centerOnly ? position !== 'center' : Boolean(rotating && axis);
      element.classList.toggle('is-rotating', rotating && !centerOnly);
      element.querySelector('use').setAttribute('href', iconPath(position));
    }
  }

  function toggleRotation() {
    if (centerOnly || gesture) return;
    rotating = !rotating;
    updateHandleAppearance();
    modeChanged(rotating);
  }

  const center = handles.get('center');
  center.on('dblclick', event => {
    L.DomEvent.stop(event.originalEvent);
    toggleRotation();
  });
  center.on('add', () => {
    center.getElement().addEventListener('keydown', event => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      L.DomEvent.stop(event);
      toggleRotation();
    });
  });

  return {
    show(target, {onlyCenter = false, rotate = false} = {}) {
      layer = target;
      centerOnly = onlyCenter;
      rotating = rotate;
      if (centerOnly) group.removeLayer(frame);
      else group.addLayer(frame);
      drawFrame(boundsPoints());
      group.addTo(map);
      updateHandleAppearance();
    },
    refresh(target) {
      if (layer === target) drawFrame(boundsPoints());
    },
    hide() {
      map.removeLayer(group);
      layer = gesture = undefined;
    },
    nudge(offset, baseline) {
      if (!layer || gesture) return null;
      const zoom = map.getZoom();
      const move = point => map.unproject(map.project(point, zoom).add(offset), zoom);
      moving(layer, true);
      layer.setLatLngs(mapVertices(layer.getLatLngs(), move));
      moving(layer, false);
      drawFrame(boundsPoints());
      if (!baseline) return layer.toGeoJSON(false).geometry;
      // Move the baseline too so the slider can still recover vertices at the new location.
      const depth = baseline.type === 'MultiPolygon' ? 2 : 1;
      const original = L.GeoJSON.coordsToLatLngs(baseline.coordinates, depth);
      const coordinates = L.GeoJSON.latLngsToCoords(mapVertices(original, move), depth, true, false);
      return {...baseline, coordinates};
    },
    get dragging() { return Boolean(gesture); },
  };
}
