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

function convexHull(points) {
  const sorted = [...points].sort((a, b) => a.x - b.x || a.y - b.y);
  function halfHull(vertices) {
    const hull = [];
    for (const point of vertices) {
      while (hull.length >= 2) {
        const [a, b] = hull.slice(-2);
        const cross = (b.x - a.x) * (point.y - a.y) - (b.y - a.y) * (point.x - a.x);
        if (cross > 0) break;
        hull.pop();
      }
      hull.push(point);
    }
    return hull.slice(0, -1);
  }
  return [...halfHull(sorted), ...halfHull(sorted.reverse())];
}

export function geometryHandles(L, map, {changed, moving}) {
  const group = L.layerGroup();
  map.createPane('geometryHandles').style.zIndex = '735';
  const frame = L.polyline([], {className: 'geometry-frame', interactive: false, pmIgnore: true}).addTo(group);
  const corners = ['nw', 'ne', 'se', 'sw'];
  const edgeAxes = {n: 'y', e: 'x', s: 'y', w: 'x'};
  const opposite = {nw: 'se', ne: 'sw', se: 'nw', sw: 'ne', n: 's', e: 'w', s: 'n', w: 'e'};
  const resizeCursors = ['ew-resize', 'nwse-resize', 'ns-resize', 'nesw-resize'];
  const orientations = new WeakMap();
  let layer, gesture;
  let centerOnly = false;

  function rotation(angle) {
    const cos = Math.cos(angle), sin = Math.sin(angle);
    return ({x, y}) => L.point(x * cos - y * sin, x * sin + y * cos);
  }

  function orientation(target, projected) {
    if (orientations.has(target)) return orientations.get(target);
    const hull = convexHull(projected);
    let bestAngle = 0, minArea = Infinity;
    for (let index = 0; index < hull.length; index += 1) {
      const {x, y} = hull[(index + 1) % hull.length].subtract(hull[index]);
      // The rectangle has the same axes every quarter turn.
      const angle = Math.atan2(y, x);
      const normalized = angle - Math.round(angle / (Math.PI / 2)) * (Math.PI / 2);
      const size = L.bounds(hull.map(rotation(-normalized))).getSize();
      const area = size.x * size.y;
      if (area < minArea * (1 - 1e-8)
          || (area <= minArea * (1 + 1e-8) && Math.abs(normalized) < Math.abs(bestAngle))) {
        bestAngle = normalized;
        minArea = area;
      }
    }
    orientations.set(target, bestAngle);
    return bestAngle;
  }

  function boundsPoints(zoom = map.getZoom()) {
    const projected = mapVertices(layer.getLatLngs(), point => map.project(point, zoom)).flat(Infinity);
    const angle = orientation(layer, projected);
    const {min: nw, max: se} = L.bounds(projected.map(rotation(-angle)));
    const center = nw.add(se).divideBy(2);
    const halfHeight = (se.y - nw.y) / 2;
    const rotate = center.subtract(L.point(0, halfHeight >= 54 ? 30 : Math.max(30, halfHeight + 24)));
    const local = {
      nw, ne: L.point(se.x, nw.y), se, sw: L.point(nw.x, se.y), center,
      n: L.point(center.x, nw.y), e: L.point(se.x, center.y),
      s: L.point(center.x, se.y), w: L.point(nw.x, center.y), rotate,
    };
    const toMap = rotation(angle);
    return Object.fromEntries(Object.entries(local).map(([name, point]) => [name, toMap(point)]));
  }

  function drawFrame(points, {zoom = map.getZoom(), grabbed} = {}) {
    const toLatLng = point => map.unproject(point, zoom);
    if (!centerOnly) frame.setLatLngs([...corners, corners[0]].map(position => toLatLng(points[position])));
    for (const [position, marker] of handles) {
      if (position !== grabbed) marker.setLatLng(toLatLng(points[position]));
      const element = marker.getElement();
      if (element && opposite[position]) {
        const {x, y} = points[position].subtract(points.center);
        const angle = Math.atan2(y, x);
        const direction = Math.round(angle / (Math.PI / 4));
        element.style.cursor = resizeCursors[(direction + 4) % 4];
        // The corner glyph is drawn along the north-east diagonal; the edge glyph is horizontal.
        const offset = edgeAxes[position] ? 0 : Math.PI / 4;
        element.querySelector('svg').style.rotate = `${angle + offset}rad`;
      }
    }
  }

  function begin(handle) {
    if (handle === 'center') moving(layer, true);
    const zoom = map.getZoom();
    const framePoints = boundsPoints(zoom);
    gesture = {
      zoom, framePoints, angle: orientations.get(layer),
      vertices: mapVertices(layer.getLatLngs(), point => map.project(point, zoom)),
      origin: opposite[handle] ? framePoints[opposite[handle]] : framePoints.center,
      start: framePoints[handle],
    };
  }

  function drag(handle, position) {
    const {zoom, vertices, framePoints, origin, start, angle} = gesture;
    const cursor = map.project(position, zoom);
    const from = start.subtract(origin), to = cursor.subtract(origin);
    let transform;
    if (handle === 'center') {
      transform = point => point.add(to);
    } else if (handle === 'rotate') {
      const delta = Math.atan2(to.y, to.x) - Math.atan2(from.y, from.x);
      const turn = rotation(delta);
      orientations.set(layer, angle + delta);
      transform = point => origin.add(turn(point.subtract(origin)));
    } else {
      const axis = edgeAxes[handle];
      const toLocal = rotation(-angle), toMap = rotation(angle);
      const initial = toLocal(from), current = toLocal(to);
      const factor = Math.max(.02, axis
        ? current[axis] / initial[axis]
        : (initial.x * current.x + initial.y * current.y) / (initial.x ** 2 + initial.y ** 2));
      const scaleX = axis === 'y' ? 1 : factor;
      const scaleY = axis === 'x' ? 1 : factor;
      transform = point => {
        const {x, y} = toLocal(point.subtract(origin));
        return origin.add(toMap(L.point(x * scaleX, y * scaleY)));
      };
    }
    const move = point => map.unproject(transform(point), zoom);
    layer.setLatLngs(mapVertices(vertices, move));
    const movedFrame = Object.fromEntries(
      Object.entries(framePoints).map(([name, point]) => [name, transform(point)]),
    );
    drawFrame(movedFrame, {zoom, grabbed: handle});
  }

  function iconPath(position) {
    const icon = position === 'center' ? 'move' : position === 'rotate' ? 'rotate'
      : edgeAxes[position] ? 'scale-edge' : 'scale-corner';
    return `/static/workbench.svg#${icon}`;
  }

  const handles = new Map([...corners, ...Object.keys(edgeAxes), 'center', 'rotate'].map(position => {
    const center = position === 'center';
    const size = edgeAxes[position] ? 20 : 24;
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
        changed(layer, center ? 'move' : position === 'rotate' ? 'rotate' : 'scale');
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
        : position === 'rotate' ? 'Arrossega per girar al voltant del centre'
          : axis ? `Canvia ${axis === 'x' ? 'l’amplada' : 'l’alçada'} des de la vora`
            : 'Canvia la mida des de la cantonada';
      element.title = label;
      element.setAttribute('aria-label', label);
      element.hidden = centerOnly && position !== 'center';
    }
  }

  map.on('zoomend', () => { if (layer && !gesture) drawFrame(boundsPoints()); });

  return {
    show(target, {onlyCenter = false} = {}) {
      layer = target;
      centerOnly = onlyCenter;
      if (centerOnly) group.removeLayer(frame);
      else group.addLayer(frame);
      group.addTo(map);
      map.getContainer().classList.toggle('geometry-transforming', !centerOnly);
      drawFrame(boundsPoints());
      updateHandleAppearance();
    },
    orientation(target) { return orientations.get(target); },
    setOrientation(target, angle) {
      if (Number.isFinite(angle)) orientations.set(target, angle);
      else orientations.delete(target);
    },
    refresh(target) {
      if (layer === target) drawFrame(boundsPoints());
    },
    hide() {
      map.removeLayer(group);
      map.getContainer().classList.remove('geometry-transforming');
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
