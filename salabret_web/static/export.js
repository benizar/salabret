(async () => {
  const el = id => document.getElementById(id);
  const enc = encodeURIComponent;
  async function json(url, options) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok) throw Error(data.detail || response.statusText);
    return data;
  }
  try {
    const state = await window.SalabretFlow.open();
    if (!state?.export) { el('status').textContent = state?.reasons?.export || 'No s’ha pogut obrir l’exportació.'; return; }
    const key = state.project, managed = !key.startsWith('external:');
    el('export-actor').value = window.SalabretSession.actor;
    el('export-actor').readOnly = Boolean(window.SalabretSession.current?.member);
    window.SalabretFlow.people(key).then(({names}) => el('export-team').replaceChildren(...names.map(name => new Option(name,name)))).catch(() => {});
    const base = `/api/workspaces/${enc(state.workspace_id)}/collections`;
    const collections = await json(base);
    for (const c of collections.filter(c => c.purpose === 'mask_output')) el('collection').add(new Option(c.name || c.collection_id,c.collection_id));
    let busy = false;
    el('export-backup').hidden = !managed;
    el('pack').hidden = !managed;
    const choices = window.packageOptions(el('export-package-options'), () => key, controls);
    function controls() {
      const actor = el('export-actor').value.trim();
      el('product').disabled = busy || !actor || !el('collection').value || !window.SalabretFlow.current?.export;
      el('pack').disabled = busy || !actor || !managed || !choices.ready();
      el('export-package-options').inert = busy;
      el('export-actor').disabled = busy;
      el('collection').disabled = busy || !el('collection').value;
    }
    el('export-actor').oninput = controls;
    el('collection').onchange = controls;
    async function publish(pack) {
      if (busy || (pack && !choices.ready())) return;
      const id = el('collection').value, actor = el('export-actor').value.trim();
      const status = el(pack ? 'location' : 'status');
      busy = true; controls(); status.textContent = pack ? 'Empaquetant…' : 'Preparant el GeoJSON…';
      try {
        const options = {method:'POST', headers:{'Content-Type':'application/json',...await window.SalabretSession.headers(key)}, body:JSON.stringify({exported_by:actor,...(pack ? {mode:choices.mode()} : {})})};
        if (pack) {
          const result = await json(`/api/control/projects/${enc(key)}/package`, options);
          status.textContent = `${result.location} · Exportat per ${result.exported_by}.`;
        } else {
          const url = `${base}/${enc(id)}/export.geojson`;
          const response = await fetch(url, options);
          if (!response.ok) throw Error((await response.json()).detail || response.statusText);
          const link = document.createElement('a'); link.href = URL.createObjectURL(await response.blob());
          link.download = `${key}-${state.calada || 'external'}-${id}-reviewed.geojson`;
          document.body.append(link); link.click(); link.remove();
          setTimeout(() => URL.revokeObjectURL(link.href), 60000);
          status.textContent = `GeoJSON exportat per ${actor}.`;
        }
      } catch(e) { status.textContent = e.message; }
      finally { busy = false; controls(); }
    }
    el('pack').onclick = () => publish(true);
    el('product').onclick = () => publish(false);
    controls();
    if (managed) choices.estimate();
  } catch(e) { el('status').textContent = e.message; }
})();
