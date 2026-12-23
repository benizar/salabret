import {rasterPreviewUrl} from './raster-preview.js';
import {referenceMapKey} from './reference-maps.js';

function imageryYear(source) {
  const knownDate = String(source?.year || source?.date || source?.edition || '');
  const match = /^(\d{4})(?:$|-\d{2}-\d{2}\b)/.exec(knownDate);
  return match ? Number(match[1]) : null;
}

/** Select imagery for regular review, spatial context and temporal comparison. */
export function reviewImagery(L, map, overviewMap, describe) {
  const select = document.getElementById('review-basemap');
  const comparisonSelect = document.getElementById('comparison-basemap');
  const dateTag = document.getElementById('detail-date-tag');
  const status = document.getElementById('review-imagery-status');
  let sources = [];
  let catalogWarning;
  let split = false;
  const messages = {detail: '', context: ''};
  function showStatus() {
    status.textContent = [
      catalogWarning,
      messages.detail,
      messages.context && messages.context !== messages.detail ? `Mapa esquerre: ${messages.context}` : '',
    ].filter(Boolean).join(' · ');
  }
  function report(side, message) {
    messages[side] = message;
    showStatus();
  }
  const detail = background(map, message => report('detail', message));
  const context = background(overviewMap, message => report('context', message));

  function attribution(source) {
    const text = document.createElement('span');
    text.textContent = source.attribution || '';
    return text.innerHTML;
  }

  function background(target, showStatus) {
    target.createPane('reviewImagery').style.zIndex = '190';
    const pane = 'reviewImagery';
    let source, layer, request, timer, objectUrl;

    function clearLayer() {
      if (layer) target.removeLayer(layer);
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      layer = objectUrl = null;
    }

    async function refresh() {
      if (!source?.value) return;
      const {x: width, y: height} = target.getSize();
      if (width <= 0 || height <= 0) return;
      const area = target.getBounds();
      const sw = target.options.crs.project(area.getSouthWest());
      const ne = target.options.crs.project(area.getNorthEast());
      const url = rasterPreviewUrl(source, 'EPSG:3857', [sw.x, sw.y, ne.x, ne.y], width, height);
      const current = new AbortController();
      request = current;
      showStatus('Carregant l’ortofoto local…');
      try {
        const response = await fetch(url, {signal: current.signal});
        if (response.status === 204) throw Error('Sense cobertura local en aquesta vista.');
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          throw Error(error.detail || 'Ortofoto local no disponible.');
        }
        const image = await response.blob();
        if (current.signal.aborted) return;
        clearLayer();
        objectUrl = URL.createObjectURL(image);
        layer = L.imageOverlay(objectUrl, area, {
          pane, alt: '', attribution: attribution(source),
        }).addTo(target);
        showStatus('');
      } catch (error) {
        if (current.signal.aborted) return;
        clearLayer();
        showStatus(error.message);
      }
    }

    function schedule() {
      clearTimeout(timer);
      request?.abort();
      if (source?.value) timer = setTimeout(refresh, 150);
    }

    target.on('moveend resize', schedule);
    return (next) => {
      if (next === source) return;
      source = next;
      schedule();
      clearLayer();
      showStatus('');
      if (source?.url) {
        layer = L.tileLayer.wms(source.url, {
          layers: source.layers || source.layer,
          format: source.format || 'image/jpeg',
          transparent: source.transparent === true,
          version: source.version || '1.1.1',
          maxZoom: Number(source.maxZoom || 24),
          updateWhenIdle: true,
          updateWhenZooming: false,
          keepBuffer: 0,
          ...source.options, pane, attribution: attribution(source),
        }).on('tileerror', () => showStatus('El WMS no ha carregat totes les imatges.'))
          .on('tileloadstart', () => showStatus('')).addTo(target);
      }
    };
  }

  const selectedSource = () => sources.find((source) => source.id === select.value);
  function populateComparisonSources() {
    const previous = comparisonSelect.value;
    const alternatives = sources.filter(source => source.url && source.id !== select.value);
    comparisonSelect.replaceChildren(new Option('Mateixa ortofoto', ''),
      ...alternatives.map(source => new Option(source.label, source.id)));
    comparisonSelect.disabled = !alternatives.length;
    comparisonSelect.value = alternatives.some(source => source.id === previous) ? previous : '';
  }

  function update() {
    const selected = selectedSource();
    const alternative = sources.find(source => source.id === comparisonSelect.value);
    detail(selected);
    select.title = select.selectedOptions[0]?.textContent || '';
    context(split ? alternative || selected : undefined);
    comparisonSelect.title = comparisonSelect.selectedOptions[0]?.textContent || '';
    const year = imageryYear(selected);
    dateTag.hidden = !split || !alternative;
    dateTag.textContent = year ? ['Base', selected.provider, year].filter(Boolean).join(' · ')
      : selected ? 'Base · data no indicada' : 'Base · sense ortofoto';
    dateTag.title = selected?.label || '';
    showStatus();
    describe(selected);
  }

  select.addEventListener('change', () => {
    populateComparisonSources();
    update();
  });
  comparisonSelect.addEventListener('change', update);
  return {
    setSources(local, configured, referenceMaps, warning) {
      const previous = select.value;
      const configuredWms = configured?.url && configured.layers ? configured : undefined;
      catalogWarning = warning;
      sources = [
        ...(local ? [{...local, id: 'local'}] : []),
        ...(configuredWms ? [{...configuredWms, id: 'configured'}] : []),
        ...referenceMaps.filter(({url, layer}) => url !== configured?.url || layer !== configured?.layers)
          .map(source => ({...source, id: referenceMapKey(source)})),
      ];
      select.replaceChildren(new Option('Sense ortofoto', ''),
        ...sources.map(source => new Option(source.label, source.id)));
      select.value = sources.some(source => source.id === previous) ? previous
        : local ? 'local' : sources.some(source => source.id === 'configured') ? 'configured' : '';
      populateComparisonSources();
      update();
    },
    setSplit(value) {
      split = value;
      update();
    },
  };
}
