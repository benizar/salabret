import {rasterPreviewUrl} from '/static/raster-preview.js';

/** Keep the last good image georeferenced until its replacement arrives. */
export function wmsBackground(host, status) {
  let visible, pending, lastUrl, lastLayer, frame;
  function align(bounds) {
    frame = bounds;
    if (!visible || !frame) return;
    const [w,s,e,n] = frame, b = visible.bounds;
    Object.assign(visible.img.style, {left:`${100*(b[0]-w)/(e-w)}%`, top:`${100*(n-b[3])/(n-s)}%`,
      width:`${100*(b[2]-b[0])/(e-w)}%`, height:`${100*(b[3]-b[1])/(n-s)}%`});
  }
  function cancel() {
    if (pending) { pending.onload = pending.onerror = null; pending.removeAttribute('src'); pending = null; }
  }
  function clear() { cancel(); host.replaceChildren(); visible = lastUrl = lastLayer = frame = null; }
  function show(layer, crs, bounds) {
    if (!layer || !bounds) {
      clear(); status.textContent = bounds ? `Vista en ${crs} · sense fons de referència.` : 'Indica un BBOX vàlid per enquadrar el mapa.';
      return;
    }
    const key = `${layer.value || layer.url}\n${layer.layer || ''}\n${crs}`;
    if (key !== lastLayer) { clear(); lastLayer = key; }
    align(bounds);
    const url = new URL(layer.value ? rasterPreviewUrl(layer, crs, bounds, 768, 384) : layer.url, location.origin);
    if (!layer.value) {
      for (const [k,v] of Object.entries({SERVICE:'WMS',VERSION:'1.1.1',REQUEST:'GetMap',LAYERS:layer.layer,
        STYLES:'',SRS:crs,BBOX:bounds.join(','),WIDTH:768,HEIGHT:384,FORMAT:'image/png'})) url.searchParams.set(k,v);
    }
    if (lastUrl === url.href) return;
    lastUrl = url.href; cancel();
    const img = new Image(); pending = img; img.alt = ''; img.draggable = false; img.referrerPolicy = 'no-referrer';
    status.textContent = `Carregant ${layer.label}…`;
    img.onload = () => {
      if (pending !== img) return;
      pending = null; visible = {img,bounds}; host.replaceChildren(img); align(frame);
      status.textContent = `${layer.attribution || layer.label} · ${crs}`;
    };
    img.onerror = () => {
      if (pending !== img) return;
      pending = visible = null; host.replaceChildren();
      status.textContent = layer.value
        ? 'Sense vista prèvia local. Apropa el mapa o tria un WMS de referència.'
        : 'WMS no disponible en aquesta vista. Pots dibuixar sobre la graella o enganxar les coordenades.';
    };
    img.src = url.href;
  }
  return {align,show,clear};
}
