// WMS 1.1.1 uses x/y order. This is intentionally not a WMS 1.3 GetMap parser.
export const validBox = b => b?.length === 4 && b.every(Number.isFinite) && b[0] < b[2] && b[1] < b[3];

export function parseExtent(text, sourceCrs) {
  let tuple = text.trim(), crs = sourceCrs;
  if (tuple.includes('=')) {
    const params = new Map();
    for (const [k,v] of new URLSearchParams(tuple.replaceAll('+','%2B'))) {
      const key = k.trim().toUpperCase();
      if (!['BBOX','SRS'].includes(key) || params.has(key)) throw Error('Usa BBOX i, opcionalment, SRS (WMS 1.1.1).');
      params.set(key,v.trim());
    }
    tuple = params.get('BBOX') || ''; crs = params.get('SRS') ?? crs;
  }
  crs = String(crs || '').trim().toUpperCase();
  if (crs === 'CRS:84') crs = 'EPSG:4326';
  if (!/^EPSG:\d{1,6}$/.test(crs)) throw Error('Indica el CRS amb &SRS=EPSG:codi.');
  const bbox = tuple.split(',').map(s => /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(s.trim()) ? Number(s) : NaN);
  if (!validBox(bbox)) throw Error('Indica quatre límits: xmin,ymin,xmax,ymax, amb els mínims menors que els màxims.');
  if (crs === 'EPSG:4326' && (bbox[0]<-180 || bbox[2]>180 || bbox[1]<-90 || bbox[3]>90)) throw Error('Les longituds o latituds queden fora de rang.');
  return {crs,bbox};
}

export const formatExtent = ({bbox,crs}) => `BBOX=${bbox.join(',')}&SRS=${crs}`;

export function zoomAt(view, anchor, factor) {
  const next = view.map((v,i) => anchor[i%2] + (v-anchor[i%2])*factor);
  return validBox(next) ? next : view;
}
