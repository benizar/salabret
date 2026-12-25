/** Draw successive cuts on one selected preview part at a time. */
export function geometryCut(L, map, color, {preview, isBusy, working, changed, feedback, applied, partLabel}) {
  const container = map.getContainer();
  let source;
  let vertices = [];
  let cuts = [];
  let parts = [];
  let selected = 0;
  let drawing = false;

  function partStyle(active) {
    return {color: active ? color : "#e2a947", weight: active ? 4 : 2, fillOpacity: active ? 0.18 : 0.07};
  }

  const pieces = L.geoJSON(null, {
    pmIgnore: true,
    style: ({properties}) => ({
      ...partStyle(properties.index === selected), className: "geometry-cut-part",
    }),
    onEachFeature(feature, layer) {
      layer.on("click", event => {
        if (isBusy() || vertices.length) return;
        L.DomEvent.stopPropagation(event);
        selected = feature.properties.index;
        highlightSelected();
      });
    },
  });
  const guide = L.polyline([], {
    color, weight: 3, dashArray: "5 4", interactive: false, pmIgnore: true,
  });
  const markers = L.layerGroup();

  function highlightSelected() {
    pieces.eachLayer(layer => {
      const active = layer.feature.properties.index === selected;
      layer.setStyle(partStyle(active));
      layer.getElement()?.classList.toggle("geometry-cut-selected", active);
    });
  }

  function clearLine() {
    vertices = [];
    guide.remove();
    markers.remove().clearLayers();
  }

  function showParts() {
    pieces.clearLayers();
    source?.getElement()?.classList.toggle("geometry-cut-source", parts.length > 0);
    if (!parts.length) {
      pieces.remove();
      return;
    }
    pieces.addData(parts.map((geometry, index) => ({
      type: "Feature", geometry, properties: {index},
    }))).addTo(map);
    highlightSelected();
  }

  async function finish(event) {
    event.preventDefault();
    if (isBusy() || vertices.length < 2) return;
    const line = guide.setLatLngs(vertices).toGeoJSON(false).geometry;
    const nextCuts = [...cuts, {part: selected, line}];
    working(true);
    try {
      ({parts} = await preview(source.toGeoJSON(false).geometry, nextCuts));
      cuts = nextCuts;
      showParts();
      applied(source);
      feedback(partLabel(parts.length));
    } catch (error) {
      feedback(error.message);
    } finally {
      clearLine();
      working(false);
      changed();
    }
  }

  map.on("mousemove", event => {
    if (drawing && vertices.length && !isBusy()) guide.setLatLngs([...vertices, event.latlng]);
  });
  map.on("click", event => {
    if (!drawing || isBusy() || vertices.at(-1)?.equals(event.latlng)) return;
    vertices.push(event.latlng);
    guide.setLatLngs(vertices).addTo(map);
    L.circleMarker(event.latlng, {
      radius: 4, color, weight: 2, fillColor: "#fff", fillOpacity: 1,
      className: "geometry-cut-vertex", interactive: false, pmIgnore: true,
    }).addTo(markers);
    markers.addTo(map);
    changed();
  });

  function stop() {
    clearLine();
    drawing = false;
    container.classList.remove("geometry-cutting");
    container.removeEventListener("contextmenu", finish);
  }

  return {
    get drawing() { return drawing; },
    get pending() { return vertices.length > 0; },
    get cuts() { return cuts; },
    get selectedPart() { return parts[selected]; },
    snapshot() { return {cuts, parts, selected}; },
    get selectedBounds() {
      return pieces.getLayers().find(layer => layer.feature.properties.index === selected)?.getBounds();
    },
    begin(layer) {
      source = layer;
      drawing = true;
      container.classList.add("geometry-cutting");
      container.addEventListener("contextmenu", finish);
    },
    stop,
    undoVertex() {
      if (!vertices.length) return false;
      vertices.pop();
      markers.removeLayer(markers.getLayers().at(-1));
      if (vertices.length) guide.setLatLngs(vertices);
      else clearLine();
      return true;
    },
    restore(layer, snapshot) {
      clearLine();
      source = layer;
      ({cuts, parts, selected} = snapshot);
      showParts();
    },
    cancelStep() {
      if (!drawing) return false;
      if (vertices.length) clearLine();
      else stop();
      return true;
    },
    clear() {
      stop();
      cuts = parts = [];
      selected = 0;
      showParts();
      source = undefined;
    },
  };
}
