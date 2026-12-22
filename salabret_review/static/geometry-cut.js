/** Draw and display a provisional split. Geometry is calculated by the review service. */
export function geometryCut(L, map, color, {preview, isBusy, working, changed, feedback}) {
  const pieces = L.geoJSON(null, {
    interactive: false, pmIgnore: true,
    style: {color, weight: 3, fillOpacity: 0.12, className: "geometry-cut-part"},
  });
  const guide = L.polyline([], {color, dashArray: "5 4", interactive: false, pmIgnore: true});
  let source, start, line;
  let drawing = false;

  map.on("mousemove", event => {
    if (drawing && start && !isBusy()) guide.setLatLngs([start, event.latlng]);
  });
  map.on("click", async event => {
    if (!drawing || isBusy()) return;
    if (!start) {
      start = event.latlng;
      guide.setLatLngs([start, start]).addTo(map);
      return;
    }
    const candidate = guide.setLatLngs([start, event.latlng]).toGeoJSON(false).geometry;
    working(true);
    try {
      const {parts} = await preview(source.toGeoJSON(false).geometry, candidate);
      drawing = false;
      line = candidate;
      map.getContainer().classList.remove("geometry-cutting");
      source.getElement()?.classList.add("geometry-cut-source");
      pieces.addData(parts).addTo(map);
      feedback(`${parts.length} captures · previsualització sense desar`);
    } catch (error) {
      start = undefined;
      feedback(error.message);
    } finally {
      guide.remove();
      working(false);
      changed();
    }
  });

  return {
    get drawing() { return drawing; },
    get line() { return line; },
    begin(layer) {
      source = layer;
      drawing = true;
      map.getContainer().classList.add("geometry-cutting");
    },
    clear() {
      source?.getElement()?.classList.remove("geometry-cut-source");
      source = start = line = undefined;
      drawing = false;
      guide.remove();
      pieces.remove().clearLayers();
      map.getContainer().classList.remove("geometry-cutting");
    },
  };
}
