import {rasterPreviewUrl} from './raster-preview.js';
import {
  automaticContext, contextMapChanged, preferredContextMap, referenceMapKey, setPreferredContextMap,
} from './reference-maps.js';

function imageryYear(source) {
  const knownDate = String(source?.year || source?.date || source?.edition || '');
  const match = /^(\d{4})(?:$|-\d{2}-\d{2}\b)/.exec(knownDate);
  return match ? Number(match[1]) : null;
}

/** Select imagery for regular review, spatial context and temporal comparison. */
export function reviewImagery(L, map, overviewMap, describe) {
  const select = document.getElementById('review-basemap');
  const contextSelect = document.getElementById('overview-basemap');
  const temporalSelect = document.getElementById('temporal-basemap');
  const dateTag = document.getElementById('detail-date-tag');
  const status = document.getElementById('review-imagery-status');
  let sources = [];
  let references = [];
  let automatic;
  let catalogWarning;
  let layout = 'detail';
  const messages = {detail: '', context: ''};
  function showStatus() {
    const comparisonLabel = layout === 'temporal' ? 'Altra data' : 'Context';
    status.textContent = [
      catalogWarning,
      messages.detail,
      messages.context && messages.context !== messages.detail ? `${comparisonLabel}: ${messages.context}` : '',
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
  const sameSeries = (source, base) => Boolean(base?.provider && base.product
    && source.provider === base.provider && source.product === base.product);

  function populateDates() {
    const baseSource = selectedSource();
    const baseYear = imageryYear(baseSource);
    const previous = temporalSelect.value;
    const editions = sources
      .map(source => ({source, year: imageryYear(source)}))
      .filter(({year}) => year && year !== baseYear)
      .sort((a, b) => b.year - a.year);
    const closest = [...editions].sort((a, b) => {
      const bySeries = Number(sameSeries(b.source, baseSource)) - Number(sameSeries(a.source, baseSource));
      if (bySeries || !baseYear) return bySeries || b.year - a.year;
      return Math.abs(a.year - baseYear) - Math.abs(b.year - baseYear) || a.year - b.year;
    })[0]?.source;
    temporalSelect.replaceChildren(...(editions.length
      ? editions.map(({source}) => new Option(source.label, source.id))
      : [new Option('Cap altra edició amb any disponible', '')]));
    temporalSelect.disabled = !editions.length;
    if (closest) {
      temporalSelect.value = editions.some(({source}) => source.id === previous) ? previous : closest.id;
    }
  }

  function update() {
    const selected = selectedSource();
    const temporal = layout === 'temporal';
    detail(selected);
    const preference = preferredContextMap();
    const preferred = references.find(source => referenceMapKey(source) === preference);
    contextSelect.value = preferred || preference === '' ? preference : automaticContext;
    select.title = select.selectedOptions[0]?.textContent || '';
    contextSelect.disabled = temporal;
    contextSelect.title = temporal ? 'Tria l’edició de comparació en Altra data.'
      : contextSelect.selectedOptions[0]?.textContent || '';
    const contextSource = contextSelect.value === automaticContext ? automatic || selected : preferred || selected;
    const comparison = temporal ? sources.find(source => source.id === temporalSelect.value) : contextSource;
    context(layout === 'detail' ? undefined : comparison);
    temporalSelect.title = temporalSelect.selectedOptions[0]?.textContent || '';
    const year = imageryYear(selected);
    dateTag.hidden = !temporal;
    dateTag.textContent = year ? ['Base', selected.provider, year].filter(Boolean).join(' · ')
      : selected ? 'Base · data no indicada' : 'Base · sense ortofoto';
    dateTag.title = selected?.label || '';
    showStatus();
    describe(selected);
  }

  select.addEventListener('change', () => {
    populateDates();
    update();
  });
  temporalSelect.addEventListener('change', update);
  contextSelect.addEventListener('change', () => setPreferredContextMap(contextSelect.value));
  window.addEventListener(contextMapChanged, update);
  return {
    setSources(local, configured, referenceMaps, matchingReference, warning) {
      const previous = select.value;
      const configuredWms = configured?.url && configured.layers ? configured : undefined;
      catalogWarning = warning;
      references = referenceMaps;
      automatic = configuredWms || matchingReference;
      sources = [
        ...(local ? [{...local, id: 'local'}] : []),
        ...(configuredWms ? [{...configuredWms, id: 'configured'}] : []),
        ...referenceMaps.filter(({url, layer}) => url !== configured?.url || layer !== configured?.layers)
          .map((source, i) => ({...source, id: `reference-${i}`})),
      ];
      select.replaceChildren(new Option('Sense ortofoto', ''),
        ...sources.map(source => new Option(source.label, source.id)));
      select.value = sources.some(source => source.id === previous) ? previous
        : local ? 'local' : sources.some(source => source.id === 'configured') ? 'configured' : '';
      contextSelect.replaceChildren(
        new Option(automatic ? `Automàtic · ${automatic.label}` : 'Automàtic · igual que el detall', automaticContext),
        new Option('Igual que el mapa de detall', ''),
        ...references.map(source => new Option(source.label, referenceMapKey(source))),
      );
      populateDates();
      update();
    },
    setLayout(value) {
      layout = value;
      update();
    },
  };
}
