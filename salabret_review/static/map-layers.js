export const layerLabel = (className, label) => (
  `<span class="layer-key ${className}"><i></i>${label}</span>`
);

/** Construct the detail/overview maps and named overlays without opening a workspace. */
export function createReviewMap(L) {
  const map = L.map("map", {
    zoomControl: true,
    maxZoom: 24,
    boxZoom: false,
  }).setView([20, 0], 2);
  const overviewMap = L.map("overview-map", {
    zoomControl: false,
    attributionControl: false,
    maxZoom: 22,
    zoomSnap: 0,
    boxZoom: false,
  }).setView([20, 0], 1);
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
    popupAnchor: [0, -15],
    html: [
      '<svg viewBox="0 0 24 24" aria-hidden="true">',
      '<path class="origin-star-halo" d="m12 1.7 3.15 6.38 7.04 1.02-5.1 4.97 1.2 7.01L12 17.77l-6.29 3.31 1.2-7.01-5.1-4.97 7.04-1.02L12 1.7Z"/>',
      '<path class="origin-star-shape" d="m12 1.7 3.15 6.38 7.04 1.02-5.1 4.97 1.2 7.01L12 17.77l-6.29 3.31 1.2-7.01-5.1-4.97 7.04-1.02L12 1.7Z"/>',
      "</svg>",
    ].join(""),
  });
  const reviewStatusLayer = L.layerGroup();
  const reviewDisplayGroup = L.layerGroup([reviewStatusLayer]).addTo(map);
  const geometryProposalLayer = L.geoJSON([], {
    style: (feature) => ({
      color: feature.properties?._proposal_state === "accepted" ? "#009E73" : "#7B5BA7",
      weight: 3,
      opacity: 0.9,
      dashArray: "7 5",
      fillColor: "#CC79A7",
      fillOpacity: 0.08,
    }),
  }).addTo(map);
  const defaultEvidence = new Set([
    "origins", "spatial_context", "cadastral_parcels",
  ]);
  const sampleScopedEvidence = new Set([
    "origins", "spatial_context", "cadastral_parcels", "chip_bounds",
  ]);
  const evidenceGroups = Object.fromEntries([
    "origins", "spatial_context", "cadastral_parcels", "candidate_buildings",
    "chip_bounds", "detections", "proposal_masks", "consensus", "masks",
    "sample_installations", "installations",
  ].map((name) => {
    const group = L.layerGroup();
    if (defaultEvidence.has(name)) group.addTo(map);
    return [name, group];
  }));
  const overviewOriginsGroup = L.layerGroup();
  const layerControl = L.control.layers(null, {
    [layerLabel("key-review", "Màscares en revisió")]: reviewDisplayGroup,
    [layerLabel("key-geometry-proposal", "Propostes geomètriques")]: geometryProposalLayer,
    [layerLabel("key-origin", "Llavors originals")]: evidenceGroups.origins,
    [layerLabel("key-context", "Entorn espacial")]: evidenceGroups.spatial_context,
    [layerLabel("key-parcel", "Geometries d’agrupació/extensió")]: evidenceGroups.cadastral_parcels,
    [layerLabel("key-building", "Edificis candidats (referència)")]: evidenceGroups.candidate_buildings,
    [layerLabel("key-chips", "Límits dels xips (context)")]: evidenceGroups.chip_bounds,
    [layerLabel("key-detection", "Caixes de detecció")]: evidenceGroups.detections,
    [layerLabel("key-proposal", "Totes les màscares de proposta")]: evidenceGroups.proposal_masks,
    [layerLabel("key-consensus", "Caixes de consens")]: evidenceGroups.consensus,
    [layerLabel("key-mask", "Màscares finals")]: evidenceGroups.masks,
    [layerLabel("key-sample", "Instal·lacions de la mostra")]: evidenceGroups.sample_installations,
    [layerLabel("key-installation", "Instal·lacions originals")]: evidenceGroups.installations,
  }, { collapsed: true }).addTo(map);

  return {map, overviewMap, originIcon, reviewStatusLayer, reviewDisplayGroup, geometryProposalLayer,
    sampleScopedEvidence, evidenceGroups, overviewOriginsGroup, layerControl};
}
