import {evidenceStyle} from './evidence-layers.js';
import {coverageLayers, markerClusters, markerDetailZoom, viewportLayers} from './map-layers.js';
import {normalizeLegacyAutomaticGrade} from './review-status.mjs';

/** Show recorded coverage and model evidence even with an empty review queue. */
export function mapCoverage(L, map, overview, groups, overviewGroups, originIcon, {report, selectParcel}) {
  let urls = {};
  let split = false;
  let matches = () => true;
  const palette = getComputedStyle(map.getContainer());
  const maskFill = palette.getPropertyValue('--fish').trim();
  const contextLine = palette.getPropertyValue('--context').trim();
  const roiLine = palette.getPropertyValue('--roi-line').trim();
  const haloLine = palette.getPropertyValue('--coverage-halo').trim();
  const originDot = L.divIcon({className: 'overview-seed-dot', iconSize: [8, 8]});
  const detail = track(map, groups);
  const context = track(overview, overviewGroups);

  function track(target, targetGroups) {
    target.createPane('surveyCoverage').style.zIndex = '390';
    target.createPane('surveyRois').style.zIndex = '389';
    target.createPane('surveyMasks').style.zIndex = '395';
    const detectionPane = target.createPane('surveyDetections');
    detectionPane.style.zIndex = '405';
    detectionPane.style.pointerEvents = 'none';
    const coverageRenderer = L.canvas({pane: 'surveyCoverage', padding: 0.1});
    const roiRenderer = L.canvas({pane: 'surveyRois', padding: 0.1});
    const maskRenderer = L.canvas({pane: 'surveyMasks', padding: 0.1});
    const detectionRenderer = L.canvas({pane: 'surveyDetections', padding: 0.1});
    let timer, pending;
    const zoomToGroup = target === overview ? bounds => map.setView(
      bounds.getCenter(), Math.max(map.getZoom() + 1, map.getBoundsZoom(bounds.pad(0.15))),
      {animate: false},
    ) : undefined;

    function render(name, doc) {
      doc = {...doc, features: doc.features.filter(feature => matches(name, feature))};
      const zoom = target.getZoom();
      const originClusters = name === 'origins' && zoom < markerDetailZoom ? markerClusters(L, {
        kind: 'seeds', label: 'llavors de l’eixida', pane: 'originalSeeds', zoomToGroup,
      }) : null;
      const originSymbol = name === 'origins' && (zoom >= markerDetailZoom ? originIcon : originClusters && originDot);
      const isRoi = name === 'roi_bounds';
      const isChip = name === 'chip_bounds';
      const isOutline = isRoi || isChip;
      const isParcel = name === 'cadastral_parcels';
      const isDetection = name === 'detections';
      const renderer = isParcel ? undefined
        : isDetection ? detectionRenderer
        : isRoi ? roiRenderer : coverageLayers.includes(name) ? coverageRenderer : maskRenderer;
      const pane = isParcel ? 'surveyParcels' : renderer.options.pane;
      if (isDetection) doc.features.forEach(normalizeLegacyAutomaticGrade);
      const outline = isRoi
        ? {color: roiLine, weight: 5, fill: false}
        : {color: '#fff', weight: 1.5, dashArray: '5 5', fill: false};
      const vectors = L.geoJSON(doc, {
        pane, renderer, interactive: isParcel, pmIgnore: true,
        style: feature => isOutline ? outline : evidenceStyle(name, feature, {maskFill, contextLine}),
        pointToLayer: (_, latlng) => originSymbol
          ? L.marker(latlng, {icon: originSymbol, pane: 'originalSeeds', interactive: false, keyboard: false, pmIgnore: true})
          : L.circleMarker(latlng, {
            pane, renderer, interactive: false, radius: name === 'origins' ? 4 : 2.5,
            color: '#563d27', weight: 1, fillColor: '#daa364', fillOpacity: 0.9,
          }),
      });
      if (isParcel) {
        vectors.on('click', event => {
          selectParcel(event.layer.feature, event);
        });
      }
      const group = targetGroups[name].clearLayers();
      if (isOutline) {
        group.addLayer(L.geoJSON(doc, {
          pane, renderer, interactive: false,
          style: {...outline, color: haloLine, weight: isRoi ? 8 : 3.5},
        }));
      }
      if (originClusters) {
        originClusters.addLayers(vectors.getLayers());
        group.addLayer(originClusters);
      } else {
        group.addLayer(vectors);
      }
    }

    async function refresh() {
      if (target.getZoom() < 5) {
        Object.values(targetGroups).forEach(group => group.clearLayers());
        report({message: '', overview: target === overview});
        return;
      }
      const area = target.getBounds().pad(0.1);
      const bounds = {
        minx: Math.max(-180, area.getWest()), miny: Math.max(-90, area.getSouth()),
        maxx: Math.min(180, area.getEast()), maxy: Math.min(90, area.getNorth()),
      };
      if (bounds.minx >= bounds.maxx || bounds.miny >= bounds.maxy) {
        Object.values(targetGroups).forEach(group => group.clearLayers());
        return;
      }
      const query = new URLSearchParams({...bounds, limit: 25_000});
      const current = new AbortController();
      pending = current;
      const checks = await Promise.all(viewportLayers.filter(name => (
        urls[name] && target.hasLayer(targetGroups[name])
      )).map(async name => {
        try {
          const response = await fetch(`${urls[name]}?${query}`, {signal: current.signal});
          if (current.signal.aborted) return '';
          if (response.status === 404 && name === 'source_seeds') {
            delete urls[name];
            report({unavailable: name});
            return '';
          }
          if (!response.ok) return 'No s’ha pogut actualitzar tota la cobertura.';
          const doc = await response.json();
          if (current.signal.aborted) return '';
          render(name, doc);
          return doc.truncated ? 'Acosta el mapa per veure tots els elements d’esta zona.' : '';
        } catch (_error) {
          return current.signal.aborted ? '' : 'No s’ha pogut actualitzar tota la cobertura.';
        }
      }));
      if (!current.signal.aborted) report({message: checks.find(Boolean) || '', overview: target === overview});
    }

    function schedule() {
      clearTimeout(timer);
      pending?.abort();
      if (target === map || split) timer = setTimeout(refresh, 120);
    }

    target.on('moveend resize', schedule);
    return schedule;
  }

  function update() {
    for (const name of viewportLayers) {
      const group = overviewGroups[name];
      if (split && urls[name] && map.hasLayer(groups[name])) {
        if (!overview.hasLayer(group)) overview.addLayer(group);
      } else {
        overview.removeLayer(group);
      }
    }
    detail();
    context();
  }

  map.on('layeradd layerremove', event => {
    if (viewportLayers.some(name => groups[name] === event.layer)) update();
  });
  return {
    setSources(paths) {
      urls = {...paths};
      update();
    },
    setSplit(enabled) {
      split = enabled;
      update();
      if (!split) report({message: '', overview: true});
    },
    setScope(predicate) {
      matches = predicate;
      for (const name of viewportLayers) {
        groups[name].clearLayers();
        overviewGroups[name].clearLayers();
      }
      update();
    },
  };
}
