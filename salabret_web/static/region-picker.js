// Coordinates are the source of truth. The viewport and its optional
// background are disposable: neither belongs in the plan or the imagery cache.
import {formatExtent, parseExtent, validBox, zoomAt} from './panels/bbox.mjs';
import {wmsBackground} from './panels/wms-background.js';

export function createRegionPicker(form, dialog) {
  const el = id => document.getElementById(id);
  const enabled = form.elements.region_enabled, extent = form.elements.region_extent;
  const map = el('region-map'), outline = el('region-outline'), service = el('region-basemap');
  const draw = el('region-draw'), surface = map.querySelector('.region-surface');
  const background = wmsBackground(el('region-background'),el('region-map-status'));
  let source = null, nativeCrs = '', view = null, viewCrs = '', maps = [], dragging = null, wheelTimer;
  let local = null;
  const region = () => { try { return parseExtent(extent.value,nativeCrs); } catch { return null; } };
  const crs = () => region()?.crs || nativeCrs;
  const box = () => region()?.bbox;

  function value() {
    if (!enabled.checked) return null;
    return parseExtent(extent.value,nativeCrs);
  }

  // Use one 2:1 frame for both GetMap and pointer coordinates, at every zoom.
  function fit(bounds, factor = 1.15) {
    const [w,s,e,n] = bounds, cx = (w+e)/2, cy = (s+n)/2;
    const span = (Math.max(e-w, 2*(n-s)) || source?.pointSpan || 1) * factor;
    const next = [cx-span/2, cy-span/4, cx+span/2, cy+span/4];
    if (validBox(next)) { view = next; viewCrs = crs(); }
  }

  function paint(b) {
    outline.hidden = !view || !validBox(b);
    if (outline.hidden) return;
    const [w,s,e,n] = view;
    Object.assign(outline.style, {left:`${100*(b[0]-w)/(e-w)}%`, top:`${100*(n-b[3])/(n-s)}%`,
      width:`${100*(b[2]-b[0])/(e-w)}%`, height:`${100*(b[3]-b[1])/(n-s)}%`});
  }

  function sync() {
    el('region-fields').hidden = !enabled.checked;
    if (!dialog.open || !enabled.checked) { background.clear(); return; }
    if (viewCrs !== crs()) view = null;
    const layer = source?.crs === crs() ? source : null;
    if (!view && /^EPSG:\d{1,6}$/.test(crs())) {
      if (validBox(box())) fit(box()); else if (layer) fit(layer.bbox);
    }
    paint(box());
    el('region-fit-layer').disabled = !layer;
    el('region-fit-box').disabled = !validBox(box());
    el('region-zoom-in').disabled = el('region-zoom-out').disabled = !view;
    draw.disabled = !view || enabled.disabled;
    background.show(service.value === 'local' ? local : maps[service.value],crs(),view);
  }

  function updateMaps(preferred = service.value) {
    service.replaceChildren(new Option('Sense ortofoto', ''),
      ...(local ? [new Option(local.label, 'local')] : []),
      ...maps.map((m,i) => new Option(m.label, String(i))));
    service.value = [...service.options].some(option => option.value === preferred)
      ? preferred : local ? 'local' : '';
    sync();
  }

  function position(event) {
    const r = map.getBoundingClientRect();
    const clamp = v => Math.max(0, Math.min(1, v));
    return [view[0] + clamp((event.clientX-r.left)/r.width)*(view[2]-view[0]),
      view[3] - clamp((event.clientY-r.top)/r.height)*(view[3]-view[1])];
  }
  function drawn(end) {
    const [x,y] = dragging.start;
    return [Math.min(x,end[0]), Math.min(y,end[1]), Math.max(x,end[0]), Math.max(y,end[1])];
  }
  function move(dx, dy) {
    view = [view[0]+dx, view[1]+dy, view[2]+dx, view[3]+dy];
    sync();
  }
  function drawing(on) { map.classList.toggle('drawing',on); draw.setAttribute('aria-pressed',String(on)); }
  draw.onclick = () => drawing(!map.classList.contains('drawing'));
  function zoom(factor, anchor) {
    if (!view) return;
    view = zoomAt(view,anchor || [(view[0]+view[2])/2,(view[1]+view[3])/2],factor);
    sync();
  }
  map.addEventListener('wheel', e => {
    if (!view || dragging || !e.deltaY) return;
    e.preventDefault();
    const pixels = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? map.clientHeight : 1);
    view = zoomAt(view,position(e),Math.exp(Math.max(-1,Math.min(1,pixels*.0025))));
    paint(box()); background.align(view);
    clearTimeout(wheelTimer); wheelTimer = setTimeout(sync,120);
  },{passive:false});
  map.onkeydown = e => {
    if (view && ['+','=','-'].includes(e.key)) { e.preventDefault(); zoom(e.key === '-' ? 2 : .5); return; }
    const step = {ArrowLeft:[-.25,0],ArrowRight:[.25,0],ArrowUp:[0,.25],ArrowDown:[0,-.25]}[e.key];
    if (view && step) { e.preventDefault(); move(step[0]*(view[2]-view[0]), step[1]*(view[3]-view[1])); }
  };
  map.onpointerdown = e => {
    if (!view || dragging || e.button !== 0) return;
    const panning = enabled.disabled || !(map.classList.contains('drawing') || e.shiftKey);
    e.preventDefault(); dragging = {start:position(e), id:e.pointerId, panning, x:e.clientX, y:e.clientY};
    map.setPointerCapture(e.pointerId);
  };
  map.onpointermove = e => {
    if (dragging?.id !== e.pointerId) return;
    if (dragging.panning) surface.style.transform = `translate(${e.clientX-dragging.x}px,${e.clientY-dragging.y}px)`;
    else paint(drawn(position(e)));
  };
  map.onpointerup = e => {
    if (dragging?.id !== e.pointerId) return;
    if (dragging.panning) {
      const {width,height} = map.getBoundingClientRect();
      move((dragging.x-e.clientX)/width*(view[2]-view[0]), (e.clientY-dragging.y)/height*(view[3]-view[1]));
      dragging = null; surface.style.transform = ''; return;
    }
    const b = drawn(position(e)); dragging = null;
    if (!enabled.disabled && validBox(b)) {
      extent.value = formatExtent({bbox:b.map(v => Number(v.toPrecision(13))), crs:viewCrs});
      drawing(false); extent.dispatchEvent(new Event('input',{bubbles:true}));
    }
    sync();
  };
  map.onlostpointercapture = () => { dragging = null; surface.style.transform = ''; paint(box()); };
  el('region-fit-layer').onclick = () => { if (source?.crs === crs()) { fit(source.bbox); sync(); } };
  el('region-fit-box').onclick = () => { if (validBox(box())) { fit(box()); sync(); } };
  for (const [id, factor] of [['region-zoom-in', .5], ['region-zoom-out', 2]]) {
    el(id).onclick = () => zoom(factor);
  }
  el('region-picker').addEventListener('input', sync);
  service.onchange = sync;
  dialog.addEventListener('close', () => {
    clearTimeout(wheelTimer); dragging = null; surface.style.transform = ''; drawing(false);
    service.value = local ? 'local' : ''; sync();
  });
  return {
    value, sync,
    set(region, defaultCrs) {
      source = view = null; viewCrs = ''; service.value = local ? 'local' : '';
      nativeCrs = (defaultCrs || '').trim().toUpperCase(); el('region-native-crs').textContent = nativeCrs || '—';
      enabled.checked = !!region; extent.value = region ? formatExtent(region) : ''; sync();
    },
    setLayer(layer) {
      source = layer.bounds ? {crs:layer.crs, bbox:layer.bounds,
        pointSpan:layer.crs === form.elements.imagery_crs.value ? Number(form.elements.context_size_m.value) : 0.01} : null;
      sync();
    },
    setMaps(services) {
      maps = services;
      updateMaps();
    },
    setRaster(value, project = '', attribution = '') {
      local = value ? {value, project, attribution, label: 'Ortofoto de la campanya · local'} : null;
      updateMaps(local ? 'local' : '');
    },
  };
};
