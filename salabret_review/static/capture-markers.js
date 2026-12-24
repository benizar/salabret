import {captureDirections} from './capture-orientation.mjs';
import {itemId, metadata} from './model-evidence.mjs';
import {sampleIdsFor} from './review-scope.mjs';
import {humanReviewStatus} from './review-status.mjs';
import {captureBadge} from './review-symbols.js';

/** Keep selected captures above the other markers and outside their clusters. */
export function captureMarkers(L, map, individual, clusters) {
  const entries = [];
  let headingFor = () => 0;
  const headingAt = (feature, center) => headingFor(metadata(feature), sampleIdsFor(feature), center);

  function rebuild(collectionLayer) {
    individual.clearLayers();
    clusters?.clearLayers();
    entries.length = 0;
    collectionLayer.eachLayer(layer => {
      const {feature} = layer;
      const center = (map.hasLayer(layer) ? layer.getCenter?.() : null)
        ?? layer.getBounds().getCenter();
      const status = humanReviewStatus(metadata(feature));
      const heading = headingAt(feature, center);
      const icon = L.divIcon({
        className: 'review-status-marker',
        iconSize: [50, 36],
        iconAnchor: [19.5, 15],
        html: captureBadge(status, heading),
      });
      const marker = L.marker(center, {
        icon, pane: 'reviewStatus', interactive: false, keyboard: false, pmIgnore: true,
      });
      entries.push({feature, marker, status, heading});
    });
  }

  async function loadOrigins(load) {
    const data = await load().catch(() => null);
    if (!data?.features) return;
    headingFor = captureDirections(
      data.features, point => map.project(point, 0), map.getPixelWorldBounds(0)?.getSize().x,
    );
    for (const entry of entries) {
      const {feature, marker, status} = entry;
      const heading = headingAt(feature, marker.getLatLng());
      if (heading === entry.heading) continue;
      entry.heading = heading;
      const icon = marker.options.icon;
      icon.options.html = captureBadge(status, heading);
      marker.setIcon(icon);
    }
  }

  function show({selectedIds, activeId, visible}) {
    const addToClusters = [];
    const removeFromClusters = [];
    const showIndividually = [];
    for (const {marker, feature} of entries) {
      const id = itemId(feature);
      const selected = selectedIds.has(id);
      const active = selected && id === activeId;
      const shown = visible(id);
      const clustered = Boolean(clusters) && shown && !selected;
      if (clusters && clusters.hasLayer(marker) !== clustered) {
        (clustered ? addToClusters : removeFromClusters).push(marker);
      }
      const icon = marker.options.icon;
      const className = [
        'review-status-marker',
        selected && 'review-marker-selected',
        active && 'review-marker-active',
      ].filter(Boolean).join(' ');
      if (icon.options.className !== className) {
        icon.options.className = className;
        marker.setIcon(icon);
        marker.setZIndexOffset(active ? 20000 : selected ? 10000 : 0);
      }
      if (clustered || !shown) individual.removeLayer(marker);
      else if (!individual.hasLayer(marker)) showIndividually.push(marker);
    }
    if (removeFromClusters.length) clusters.removeLayers(removeFromClusters);
    if (addToClusters.length) clusters.addLayers(addToClusters);
    showIndividually.forEach(marker => individual.addLayer(marker));
  }

  return {rebuild, loadOrigins, show};
}
