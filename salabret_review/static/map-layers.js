import {humanReviewColors} from './review-status.mjs';

export const coverageLayers = ["source_seeds", "origins", "roi_bounds", "chip_bounds"];
export const viewportLayers = [...coverageLayers, "cadastral_parcels", "detections", "proposal_masks", "masks"];
export const markerDetailZoom = 19;

/** Group nearby map symbols at overview scales, keeping their layer and meaning separate. */
export function markerClusters(L, {kind, label, pane, zoomToGroup}) {
  const group = L.markerClusterGroup?.({
    clusterPane: pane,
    maxClusterRadius: 55,
    disableClusteringAtZoom: markerDetailZoom,
    animate: false,
    showCoverageOnHover: false,
    spiderfyOnMaxZoom: false,
    zoomToBoundsOnClick: !zoomToGroup,
    iconCreateFunction(cluster) {
      const count = cluster.getChildCount();
      const content = document.createElement('button');
      content.type = 'button';
      content.textContent = count.toLocaleString('ca');
      cluster.options.title = `${content.textContent} ${label} · Acosta el mapa`;
      content.setAttribute('aria-label', cluster.options.title);
      cluster.options.keyboard = false;
      cluster.options.pmIgnore = true;
      const width = Math.max(34, 18 + content.textContent.length * 8);
      return L.divIcon({
        className: `map-cluster map-cluster-${kind}`,
        html: content,
        iconSize: [width, 34],
        // Leave the cluster centre free for the selected capture or the other kind of group.
        iconAnchor: [width / 2, kind === 'seeds' ? -13 : 47],
      });
    },
  });
  if (zoomToGroup) group?.on('clusterclick', event => zoomToGroup(event.layer.getBounds()));
  return group;
}

function addLayerGroups(map, panel, sections) {
  const entries = new Map();
  for (const [section, heading, layers] of sections) {
    const group = document.createElement('fieldset');
    group.className = 'legend-layer-group';
    group.dataset.layerGroup = section;
    group.innerHTML = `<legend><label><input type="checkbox" checked>${heading}</label></legend>
      <div class="legend-layer-options"></div>`;
    const visibility = group.querySelector('input');
    const options = group.querySelector('.legend-layer-options');
    const syncLayers = new Set();
    const update = () => {
      group.classList.toggle('is-muted', !visibility.checked);
      for (const syncVisibility of syncLayers) syncVisibility();
    };
    visibility.addEventListener('change', update);
    for (const [key, text, layer] of layers) {
      const row = document.createElement('label');
      row.innerHTML = `<input type="checkbox"><span class="layer-key ${key}"><i aria-hidden="true"></i>${text}</span>`;
      const choice = row.querySelector('input');
      choice.checked = map.hasLayer(layer);
      const syncVisibility = () => {
        if (visibility.checked && choice.checked) map.addLayer(layer);
        else map.removeLayer(layer);
      };
      syncLayers.add(syncVisibility);
      choice.addEventListener('change', syncVisibility);
      options.append(row);
      entries.set(layer, {
        remove() {
          syncLayers.delete(syncVisibility);
          row.remove();
          map.removeLayer(layer);
          group.hidden = !options.childElementCount;
        },
        show() {
          visibility.checked = choice.checked = true;
          update();
        },
      });
    }
    panel.append(group);
  }
  return {
    removeLayer: layer => entries.get(layer)?.remove(),
    showLayer: layer => entries.get(layer)?.show(),
  };
}

/** Construct the review map, its synchronized comparison map and named overlays. */
export function createReviewMap(L) {
  const map = L.map("map", {
    zoomControl: true,
    maxZoom: 24,
    boxZoom: false,
    trackResize: false,
  }).setView([20, 0], 2);
  const overviewMap = L.map("overview-map", {
    zoomControl: false,
    inertia: false,
    scrollWheelZoom: false,
    doubleClickZoom: false,
    touchZoom: false,
    keyboard: false,
    maxZoom: 24,
    zoomSnap: 0,
    boxZoom: false,
    trackResize: false,
  }).setView([20, 0], 1);
  for (const [direction, label] of [['in', 'Acosta el mapa'], ['out', 'Allunya el mapa']]) {
    const button = map.getContainer().querySelector(`.leaflet-control-zoom-${direction}`);
    button.title = label;
    button.setAttribute('aria-label', label);
  }
  // Keep the clickable parcel beneath Leaflet's default pane for review masks.
  map.createPane("reviewEvidence").style.zIndex = 397;
  for (const target of [map, overviewMap]) {
    target.createPane("surveyParcels").style.zIndex = 398;
  }
  map.createPane("originalSeeds");
  map.getPane("originalSeeds").style.zIndex = 690;
  overviewMap.createPane("originalSeeds");
  overviewMap.getPane("originalSeeds").style.zIndex = 690;
  map.createPane("reviewStatus");
  map.getPane("reviewStatus").style.zIndex = 675;

  const originIcon = L.divIcon({
    className: "origin-star-marker",
    iconSize: [30, 30],
    iconAnchor: [15, 15],
    html: [
      '<svg viewBox="0 0 24 24" aria-hidden="true">',
      '<path class="origin-star-halo" d="m12 1.7 3.15 6.38 7.04 1.02-5.1 4.97 1.2 7.01L12 17.77l-6.29 3.31 1.2-7.01-5.1-4.97 7.04-1.02L12 1.7Z"/>',
      '<path class="origin-star-shape" d="m12 1.7 3.15 6.38 7.04 1.02-5.1 4.97 1.2 7.01L12 17.77l-6.29 3.31 1.2-7.01-5.1-4.97 7.04-1.02L12 1.7Z"/>',
      "</svg>",
    ].join(""),
  });
  const reviewStatusLayer = L.layerGroup();
  const reviewStatusClusters = markerClusters(L, {
    kind: "captures", label: "captures", pane: "reviewStatus",
  });
  const reviewDisplayGroup = L.layerGroup(
    reviewStatusClusters ? [reviewStatusClusters, reviewStatusLayer] : [reviewStatusLayer],
  ).addTo(map);
  const geometryProposalLayer = L.geoJSON([], {
    interactive: false,
    style: (feature) => ({
      color: feature.properties?._proposal_state === "accepted" ? humanReviewColors.accepted : "#7B5BA7",
      weight: 3,
      opacity: 0.9,
      dashArray: "7 5",
      fillColor: "#CC79A7",
      fillOpacity: 0.08,
    }),
  }).addTo(map);
  const defaultEvidence = new Set([
    ...coverageLayers, "spatial_context", "cadastral_parcels",
  ]);
  const sampleScopedEvidence = new Set([
    "spatial_context", "roi_bounds",
  ]);
  const evidenceGroups = Object.fromEntries([
    ...coverageLayers, "spatial_context", "cadastral_parcels", "candidate_buildings",
    "roi_retry_seeds", "roi_retry_fragments",
    "detections", "proposal_masks", "consensus", "masks",
    "sample_installations", "installations",
  ].map((name) => {
    const group = L.layerGroup();
    if (defaultEvidence.has(name)) group.addTo(map);
    return [name, group];
  }));
  const overviewCoverage = Object.fromEntries(viewportLayers.map(name => [name, L.layerGroup()]));
  const sections = [
    ["review", "Revisió", [
      ["key-review", "Màscares en revisió", reviewDisplayGroup],
      ["key-geometry-proposal", "Propostes geomètriques", geometryProposalLayer],
    ]],
    ["coverage", "Cobertura", [
      ["key-roi", "Calades (ROI)", evidenceGroups.roi_bounds],
      ["key-chips", "Tots els xips del model", evidenceGroups.chip_bounds],
      ["key-origin", "Llavors de l’eixida", evidenceGroups.origins],
      ["key-source-origin", "Totes les llavors de la font", evidenceGroups.source_seeds],
      ["key-retry-seed", "Llavors derivades de repesca", evidenceGroups.roi_retry_seeds],
      ["key-retry-fragment", "Fragments originals de vora", evidenceGroups.roi_retry_fragments],
    ]],
    ["context", "Entorn", [
      ["key-context", "Entorn espacial", evidenceGroups.spatial_context],
      ["key-parcel", "Geometries d’agrupació/extensió", evidenceGroups.cadastral_parcels],
      ["key-building", "Edificis candidats (referència)", evidenceGroups.candidate_buildings],
    ]],
    ["models", "Resultats dels models", [
      ["key-detection", "Caixes de detecció", evidenceGroups.detections],
      ["key-proposal", "Totes les màscares de proposta", evidenceGroups.proposal_masks],
      ["key-consensus", "Caixes de consens", evidenceGroups.consensus],
      ["key-mask", "Màscares finals", evidenceGroups.masks],
      ["key-sample", "Candidats de la mostra", evidenceGroups.sample_installations],
      ["key-installation", "Candidats de l’eixida", evidenceGroups.installations],
    ]],
  ];
  // Use Leaflet's collapsible control; the child checkboxes retain their choices
  // independently of whether a group is currently displayed on either map.
  const control = L.control.layers(null, {}, {collapsed: true}).addTo(map);
  const container = control.getContainer();
  const panel = container.querySelector('.leaflet-control-layers-list');
  const toggle = container.querySelector('.leaflet-control-layers-toggle');
  toggle.title = 'Capes i llegenda';
  toggle.setAttribute('aria-label', toggle.title);
  const backgrounds = document.createElement('fieldset');
  backgrounds.className = 'legend-backgrounds';
  backgrounds.innerHTML = `
    <legend>Fons del mapa</legend>
    <select id="review-basemap" aria-label="Ortofoto de revisió"><option value="">Sense ortofoto</option></select>
  `;
  const scope = document.createElement('fieldset');
  scope.id = 'review-layer-scope';
  scope.className = 'legend-scope';
  scope.hidden = true;
  scope.innerHTML = `
    <legend>Abast de les capes d’origen</legend>
    <div>
      <label><input type="radio" name="layer-scope" value="all" checked>Tota la vista</label>
      <label><input type="radio" name="layer-scope" value="capture">Captura activa</label>
      <label><input type="radio" name="layer-scope" value="others">Resta</label>
    </div>`;
  panel.prepend(backgrounds, scope);
  const layerControl = addLayerGroups(map, panel, sections);

  return {map, overviewMap, originIcon, reviewStatusLayer, reviewStatusClusters, reviewDisplayGroup, geometryProposalLayer,
    sampleScopedEvidence, evidenceGroups, overviewCoverage, layerControl};
}
