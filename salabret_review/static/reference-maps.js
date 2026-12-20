const storageKey = 'salabret:context-wms';
export const contextMapChanged = 'salabret:context-map-changed';
export const automaticContext = 'auto';
export const referenceMapKey = ({url, layer, layers}) => JSON.stringify([url, layer || layers]);
let current;

window.addEventListener('storage', event => {
  if (event.key !== storageKey) return;
  current = event.newValue ?? automaticContext;
  window.dispatchEvent(new Event(contextMapChanged));
});

export function preferredContextMap() {
  if (current !== undefined) return current;
  try { return localStorage.getItem(storageKey) ?? automaticContext; } catch { return automaticContext; }
}

export function setPreferredContextMap(value) {
  current = value;
  try { localStorage.setItem(storageKey, current); } catch { /* The tab still keeps the choice. */ }
  window.dispatchEvent(new Event(contextMapChanged));
}

export function mountReferenceMaps(button, dialog) {
  const choices = dialog.querySelector('fieldset');
  const legend = choices.querySelector('legend');
  const status = dialog.querySelector('[role=status]');
  let pending;

  function option(label, value, detail) {
    const row = document.createElement('label');
    const control = document.createElement('input');
    const text = document.createElement('span');
    control.type = 'radio';
    control.name = 'context-wms';
    control.value = value;
    control.checked = value === preferredContextMap();
    text.textContent = label;
    if (detail) {
      const small = document.createElement('small');
      small.textContent = detail;
      text.append(small);
    }
    row.append(control, text);
    return row;
  }

  button.onclick = async () => {
    dialog.showModal();
    pending?.abort();
    pending = new AbortController();
    const {signal} = pending;
    const project = new URLSearchParams(location.search).get('project');
    const url = new URL('/api/control/spatial/roots', location.origin);
    if (project && !project.startsWith('external:')) url.searchParams.set('project', project);
    choices.replaceChildren(legend);
    status.textContent = 'Carregant els WMS…';
    try {
      const response = await fetch(url, {signal});
      if (!response.ok) throw Error();
      const {reference_maps: maps = [], reference_map_warning: warning} = await response.json();
      if (signal.aborted) return;
      choices.append(
        option('Automàtic segons l’ortofoto de la calada', automaticContext),
        option('Igual que el mapa de detall', ''),
        ...maps.map(map => option(map.label, referenceMapKey(map), map.attribution)),
      );
      status.textContent = warning || (maps.length ? '' : 'No hi ha serveis WMS configurats.');
    } catch {
      if (!signal.aborted) status.textContent = 'No s’ha pogut carregar la llista de WMS.';
    }
  };
  choices.onchange = event => {
    setPreferredContextMap(event.target.value);
    status.textContent = 'Fons de context actualitzat.';
  };
}
