const storageKey = 'salabret:context-wms';
export const contextMapChanged = 'salabret:context-map-changed';
export const referenceCatalogChanged = 'salabret:reference-catalog-changed';
export const automaticContext = 'auto';
export const referenceMapKey = ({url, layer, layers}) => JSON.stringify([url, layer || layers]);
let current;
const searchText = value => String(value ?? '').toLowerCase().normalize('NFD')
  .replace(/\p{Diacritic}/gu, '').replace(/\b(?:irc|infrared|infraroja?)\b/g, 'infraroig');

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

/** Show a project's web catalog alongside its display preference. */
export function mountReferenceMaps(button, dialog, projectSlug) {
  const choices = dialog.querySelector('select');
  const table = dialog.querySelector('.map-resource-table');
  const rows = table.querySelector('tbody');
  const search = dialog.querySelector('#map-resource-search');
  const status = dialog.querySelector('#map-resource-status');
  const form = dialog.querySelector('#map-resource-form');
  const formMessage = dialog.querySelector('#map-resource-save-status');
  const addEntry = dialog.querySelector('#new-map-resource');
  let pending, maps, warning;
  const mapScope = map => map.scope === 'project' ? 'Campanya' : 'Servidor';

  function resourceRow(map) {
    const row = document.createElement('tr');
    const name = row.insertCell();
    const link = document.createElement('a');
    link.href = map.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = map.label;
    const attribution = document.createElement('small');
    attribution.textContent = map.attribution;
    name.append(link, attribution);
    row.insertCell().textContent = map.year ?? '—';
    row.insertCell().textContent = map.layer;
    row.insertCell().textContent = mapScope(map);
    return row;
  }

  function filterCatalog() {
    if (!maps) return;
    const terms = searchText(search.value).trim().split(/\s+/).filter(Boolean);
    const filtered = maps.filter(map => {
      const text = searchText([map.label, map.year, map.layer, map.provider, map.product,
        map.attribution, mapScope(map)].join(' '));
      return terms.every(term => text.includes(term));
    });
    const preference = preferredContextMap();
    const selected = maps.find(map => referenceMapKey(map) === preference);
    const options = selected && !filtered.includes(selected) ? [selected, ...filtered] : filtered;
    choices.replaceChildren(
      new Option('Automàtic segons l’ortofoto de l’eixida', automaticContext),
      new Option('Igual que el mapa de detall', ''),
      ...options.map(map => new Option(map.label, referenceMapKey(map))),
    );
    choices.value = preference === '' || selected ? preference : automaticContext;
    rows.replaceChildren(...filtered.map(resourceRow));
    table.hidden = !filtered.length;
    status.textContent = [
      warning,
      filtered.length ? `${filtered.length} de ${maps.length} capes WMS.`
        : maps.length ? 'Cap capa coincideix amb la cerca.' : 'No hi ha serveis WMS configurats.',
    ].filter(Boolean).join(' ');
  }

  function showForm(open) {
    form.hidden = !open;
    addEntry.setAttribute('aria-expanded', String(open));
    if (open) form.elements.label.focus();
  }

  function refreshAccess() {
    const slug = projectSlug();
    button.hidden = !slug;
    if (dialog.open && dialog.dataset.project !== slug) dialog.close();
  }

  refreshAccess();
  window.addEventListener('salabret:project-changed', refreshAccess);
  dialog.addEventListener('close', () => {
    if (!dialog.open) pending?.abort();
  });
  async function load(project) {
    pending?.abort();
    pending = new AbortController();
    const {signal} = pending;
    maps = undefined;
    choices.disabled = true;
    choices.replaceChildren();
    rows.replaceChildren();
    table.hidden = true;
    status.textContent = 'Carregant els WMS…';
    try {
      const response = await fetch(`/api/control/projects/${encodeURIComponent(project)}/map-resources`, {signal});
      if (!response.ok) throw Error();
      const data = await response.json();
      if (signal.aborted) return;
      maps = data.reference_maps || [];
      warning = data.reference_map_warning;
      choices.disabled = false;
      filterCatalog();
    } catch {
      if (!signal.aborted) status.textContent = 'No s’ha pogut consultar el catàleg WMS de la campanya.';
    }
  }

  button.onclick = () => {
    const project = projectSlug();
    if (!project) return;
    dialog.dataset.project = project;
    form.reset();
    formMessage.textContent = '';
    search.value = '';
    showForm(false);
    dialog.showModal();
    load(project);
  };
  search.oninput = filterCatalog;
  addEntry.onclick = () => showForm(form.hidden);
  dialog.querySelector('#cancel-map-resource').onclick = () => {
    showForm(false);
    addEntry.focus();
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const project = dialog.dataset.project;
    if (!project || form.getAttribute('aria-busy') === 'true') return;
    form.setAttribute('aria-busy', 'true');
    const submit = form.querySelector('button');
    submit.disabled = true;
    const payload = Object.fromEntries([...new FormData(form)]
      .map(([key, value]) => [key, value.trim()]).filter(([, value]) => value));
    if (payload.year) payload.year = Number(payload.year);
    try {
      const headers = await window.SalabretSession.headers(project);
      const response = await fetch(`/api/control/projects/${encodeURIComponent(project)}/map-resources`, {
        method: 'POST', headers: {...headers, 'Content-Type': 'application/json'}, body: JSON.stringify(payload),
      });
      if (!response.ok) throw Error((await response.json()).detail);
      window.dispatchEvent(new Event(referenceCatalogChanged));
      if (dialog.open && dialog.dataset.project === project) {
        form.reset();
        showForm(false);
        addEntry.focus();
        formMessage.textContent = 'WMS desat a la campanya.';
        await load(project);
      }
    } catch (error) {
      if (dialog.open && dialog.dataset.project === project) formMessage.textContent = error.message;
    } finally {
      form.removeAttribute('aria-busy');
      submit.disabled = false;
    }
  };
  choices.onchange = event => {
    setPreferredContextMap(event.target.value);
    status.textContent = 'Fons de context actualitzat.';
  };
}
