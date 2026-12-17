import {byId, replaceOptions} from './dom.js';
import {vectorSourceSummary} from './vector-source.mjs';
import {vectorMetadata} from './source-metadata.js';

/** Browse authorized roots. Only accepting an inspected layer changes the project form. */
export function spatialPicker({request, onMaps, onVector, onRaster, vectorLabels}) {
  const {selectableLayers, byteSize} = window.SalabretSegmentLogic;
  const ui = {
    spatialDialog: byId("spatial-dialog"),
    spatialEntries: byId("spatial-entries"),
    spatialInspection: byId("spatial-inspection"),
    spatialMessage: byId("spatial-message"),
  };
  let browseRevision = 0;
  let spatialCatalog = { roots: [], formats: [] };
  let spatialTarget = null;
  let spatialLocation = { rootId: null, path: "", parent: null };
  let inspectedDataset = null;
  function selectedInspectedLayer() {
    const name = byId("spatial-layer").value;
    return inspectedDataset?.layers.find((layer) => layer.name === name) || null;
  }

  function renderSpatialLayer() {
    const layer = selectedInspectedLayer();
    if (!layer) return;
    byId('use-spatial-dataset').disabled = !layer.crs;
    const extent = spatialTarget === 'context' && byId('context-role').value === 'extent_local';
    byId('parcel-id-field').hidden = !extent;
    if (extent) {
      const fields = layer.fields.map(f => ({value:f.name, label:f.name}));
      const preferred = ['parcel_ref','nationalCadastralReference','localId'].find(k => fields.some(f => f.value === k));
      replaceOptions(byId('parcel-id'), fields, preferred || fields[0]?.value || '');
      byId('use-spatial-dataset').disabled ||= !fields.length || !/polygon/i.test(layer.geometry);
    }
    byId("spatial-layer-summary").textContent = [
      layer.geometry || "geometria desconeguda",
      layer.crs || "CRS no declarat",
      layer.driver,
      ...vectorSourceSummary(vectorMetadata(inspectedDataset,layer),byteSize,vectorLabels,document.documentElement.lang),
    ].filter(Boolean).join(" · ");
    byId("spatial-fields").replaceChildren(...(layer.fields || []).map((field) => {
      const tag = document.createElement("span");
      tag.textContent = `${field.name} · ${field.type}`;
      return tag;
    }));
  }

  function renderSpatialInspection(payload) {
    inspectedDataset = payload;
    ui.spatialInspection.hidden = false;
    byId("spatial-dataset-name").textContent = payload.dataset.name;
    byId("spatial-layer").parentElement.hidden = Boolean(payload.raster);
    byId('pantena-preview').textContent = payload.pantena ?
      [payload.pantena.id || payload.pantena.municipality, payload.pantena.provider,
        payload.pantena.year, payload.pantena.attribution].filter(Boolean).join(' · ') : 'Sense manifest de Pantena per a aquest fitxer.';
    byId('vrt-edition').hidden = !payload.raster;
    byId('context-role').parentElement.hidden = spatialTarget !== 'context';
    byId('context-role').value = 'local';
    byId('parcel-id-field').hidden = true;
    if (payload.raster) {
      const raster = payload.raster;
      byId("spatial-layer-summary").textContent = `${raster.width} × ${raster.height} · ${raster.bands} bandes · ${raster.crs || "sense CRS"} · ${raster.dependencies} fitxers`;
      byId("spatial-fields").replaceChildren();
      byId("use-spatial-dataset").disabled = !(raster.resolution_m > 0) || raster.bands < 3;
      for (const [key, val] of Object.entries({provider: payload.pantena?.provider, year: payload.pantena?.year,
        attribution: payload.pantena?.attribution, license: payload.pantena?.license})) byId(`vrt-${key}`).value = val ?? '';
      return;
    }
    const layers = selectableLayers(spatialTarget, payload.layers);
    replaceOptions(
      byId("spatial-layer"),
      layers.map((layer) => ({
        value: layer.name,
        label: `${layer.name} · ${layer.geometry} · ${layer.crs || "CRS no declarat"}`,
      })),
    );
    byId("use-spatial-dataset").disabled = !layers.length;
    if (!layers.length) {
      byId("spatial-layer-summary").textContent = spatialTarget === "seeds"
        ? "Sense capes de punts"
        : "Sense capes geomètriques";
      byId("spatial-fields").replaceChildren();
    }
    renderSpatialLayer();
  }

  async function inspectSpatial(rootId, path) {
    const revision = ++browseRevision;
    ui.spatialMessage.textContent = "Llegint capes i camps…";
    ui.spatialInspection.hidden = true;
    try {
      const payload = await request("/api/control/spatial/inspect", {
        method: "POST",
        body: JSON.stringify({ root_id: rootId, path, kind: spatialTarget === "imagery" ? "raster" : "vector" }),
      });
      if (revision !== browseRevision || !ui.spatialDialog.open) return;
      renderSpatialInspection(payload);
      if (payload.raster) {
        ui.spatialMessage.textContent = byId('use-spatial-dataset').disabled ? 'Cal un VRT de tres bandes amb CRS projectat en metres.' : 'Comprova la procedència i l’edició abans de carregar el mosaic.';
        return;
      }
      const count = selectableLayers(spatialTarget, payload.layers).length;
      ui.spatialMessage.textContent = count
        ? `${count} capa o capes geomètriques compatibles.`
        : spatialTarget === "seeds"
          ? "El dataset no conté capes de punts."
          : "El dataset no conté capes geomètriques.";
    } catch (error) {
      ui.spatialMessage.textContent = error.message;
    }
  }

  function spatialEntryButton(entry) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `spatial-entry ${entry.kind}`;
    const name = document.createElement("b");
    name.textContent = entry.name;
    const detail = document.createElement("span");
    detail.textContent = entry.kind === "directory" ? "Carpeta" : entry.format;
    button.append(name, detail);
    button.addEventListener("click", () => {
      if (entry.kind === "directory") browseSpatialDirectory(spatialLocation.rootId, entry.path);
      else inspectSpatial(spatialLocation.rootId, entry.path);
    });
    return button;
  }

  async function browseSpatialDirectory(rootId, path = "") {
    const revision = ++browseRevision;
    ui.spatialMessage.textContent = "Carregant la carpeta…";
    ui.spatialInspection.hidden = true;
    try {
      const params = new URLSearchParams({ root_id: rootId, path, kind: spatialTarget === "imagery" ? "raster" : "vector" });
      const payload = await request(`/api/control/spatial/entries?${params}`);
      if (revision !== browseRevision || !ui.spatialDialog.open) return;
      spatialLocation = {
        rootId: payload.root_id,
        path: payload.path,
        parent: payload.parent,
      };
      byId("spatial-root").value = payload.root_id;
      byId("spatial-path").textContent = `/${payload.path}`;
      byId("spatial-parent").disabled = payload.parent == null;
      const entries = payload.entries.map(spatialEntryButton);
      if (!entries.length) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        empty.textContent = "No hi ha datasets compatibles en aquesta carpeta.";
        entries.push(empty);
      }
      ui.spatialEntries.replaceChildren(...entries);
      ui.spatialMessage.textContent = `${payload.entries.length} entrades compatibles.`;
    } catch (error) {
      ui.spatialMessage.textContent = error.message;
    }
  }

  async function loadSpatialCatalog() {
    spatialCatalog = await request("/api/control/spatial/roots");
    onMaps(spatialCatalog.reference_maps || []);
    replaceOptions(
      byId("spatial-root"),
      spatialCatalog.roots.map((root) => ({ value: root.id, label: root.label })),
    );
    byId("spatial-formats").textContent = `Formats: ${spatialCatalog.formats
      .map((format) => `${format.name} (${format.extensions.join(", ")})`).join(" · ")}`;
  }

  async function openSpatialBrowser(target) {
    spatialTarget = target;
    const formats = target === "imagery" ? spatialCatalog.raster_formats : spatialCatalog.formats;
    byId("spatial-formats").textContent = `Formats: ${(formats || []).map((entry) => entry.name).join(" · ")}`;
    inspectedDataset = null;
    byId("spatial-dialog-title").textContent = target === "imagery" ? "Selecciona el mosaic VRT de Pantena" : target === "seeds"
      ? "Selecciona les llavors"
      : "Selecciona la font d’entorn";
    ui.spatialInspection.hidden = true;
    ui.spatialMessage.textContent = "";
    ui.spatialDialog.showModal();
    if (!spatialCatalog.roots.length) {
      ui.spatialEntries.replaceChildren();
      ui.spatialMessage.textContent = "No hi ha arrels d’entrada configurades al servidor.";
      return;
    }
    const rootId = spatialLocation.rootId || (spatialCatalog.roots.find(root => root.id === 'pantena') || spatialCatalog.roots[0]).id;
    await browseSpatialDirectory(rootId, spatialLocation.rootId === rootId ? spatialLocation.path : "");
  }

  byId("close-spatial-dialog").addEventListener("click", () => ui.spatialDialog.close());
  byId("spatial-root").addEventListener("change", (event) => {
    browseSpatialDirectory(event.target.value, "");
  });
  byId("spatial-parent").addEventListener("click", () => {
    if (spatialLocation.parent != null) {
      browseSpatialDirectory(spatialLocation.rootId, spatialLocation.parent);
    }
  });
  byId("spatial-layer").addEventListener("change", renderSpatialLayer);
  byId('context-role').addEventListener('change', renderSpatialLayer);
  byId("use-spatial-dataset").addEventListener("click", () => {
    if (spatialTarget === "imagery" && inspectedDataset?.raster) {
      const edition = ['provider','year','attribution','license'].map(k => byId(`vrt-${k}`));
      const missing = edition.find(el => !el.value.trim());
      if (missing) { missing.reportValidity(); missing.focus(); return; }
      const [provider, year, attribution, license] = edition.map(el => el.value.trim());
      onRaster(inspectedDataset, {provider, year, attribution, license});
      ui.spatialDialog.close();
      return;
    }
    const layer = selectedInspectedLayer();
    if (!inspectedDataset || !layer || !spatialTarget) return;
    if (!layer.crs) { ui.spatialMessage.textContent = 'La capa necessita un CRS declarat.'; return; }
    const extent = spatialTarget === 'context' && byId('context-role').value === 'extent_local';
    if (extent && !/polygon/i.test(layer.geometry)) { ui.spatialMessage.textContent = 'L’agrupació necessita una capa poligonal.'; return; }
    onVector(spatialTarget, inspectedDataset, layer, extent ? 'extent_local' : 'local', extent ? byId('parcel-id').value : '');
    ui.spatialDialog.close();
  });
  return {open:openSpatialBrowser, load:() => loadSpatialCatalog().catch(error => {ui.spatialMessage.textContent = error.message;})};
}
