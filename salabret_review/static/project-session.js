// One self-declared session in this tab, not a login. Explicitly opening a
// project starts afresh; moving between its phases or reloading resumes it.
(() => {
  const key = 'salabret:project-session:1';
  let live = null, target, pending = Promise.resolve(), ticket = 0;
  try { live = JSON.parse(sessionStorage.getItem(key)); } catch {}
  let newVisit = performance.getEntriesByType('navigation')[0]?.type === 'navigate' &&
    (!document.referrer || new URL(document.referrer).origin !== location.origin || new URLSearchParams(location.search).has('reopen'));
  const url = slug => `/api/control/projects/${encodeURIComponent(slug)}/sessions`;
  const header = s => s?.token ? {'X-Salabret-Session':s.token} : {};
  function remember(value) {
    live = value;
    try { if (value) sessionStorage.setItem(key,JSON.stringify(value)); else sessionStorage.removeItem(key); } catch {}
    let label = document.querySelector('.desk-status .session-label');
    if (!label) { label = document.createElement('span'); label.className = 'session-label'; document.querySelector('.desk-status')?.append(label); }
    label.textContent = value?.member ? `${value.member.role_label}: ${value.member.name}`
      : value ? `Operador: ${value.actor === 'Furtiu' ? 'Furtiu (anònim)' : value.actor}` : '';
    label.hidden = !value;
    document.dispatchEvent(new Event('project-session-changed'));
  }
  async function result(response) {
    const body = await response.json();
    if (!response.ok) throw Error(body.detail || response.statusText);
    return body;
  }
  function enter(slug, {fresh=false,adopt=null}={}) {
    slug = slug && !slug.startsWith('external:') ? slug : '';
    if (newVisit) {fresh = !adopt; newVisit = false;}
    if (!fresh && !adopt && slug === target) return pending;
    target = slug; const seq = ++ticket;
    pending = pending.catch(()=>{}).then(async () => {
      if (seq !== ticket) return null;
      if (live && (live.slug !== slug || fresh || adopt && adopt.id !== live.id)) {
        await fetch(url(live.slug)+'/current',{method:'DELETE',headers:header(live)}).catch(()=>{});
        remember(null);
      }
      if (!slug) { remember(null); return null; }
      let session = adopt;
      if (!session) {
        let response = await fetch(url(slug),{method:'POST',headers:header(live)});
        if (response.status === 409 && live) response = await fetch(url(slug),{method:'POST'});
        session = await result(response);
      }
      remember({slug,...session}); return live;
    }).catch(error => { if (seq === ticket) target = undefined; throw error; });
    return pending;
  }
  async function headers(slug) {
    if (!slug || slug.startsWith('external:')) return {};
    const s = await enter(slug);
    if (s?.slug !== slug || target !== slug) throw Error('Ha canviat la campanya de la sessió.');
    return header(s);
  }
  async function identify(slug,actor) {
    const h = await headers(slug), previous = live;
    const updated = await result(await fetch(url(slug)+'/current',{method:'PATCH',headers:{...h,'Content-Type':'application/json'},body:JSON.stringify({actor})}));
    if (live === previous && slug === target) remember({...previous,...updated});
  }
  window.SalabretSession = {enter,headers,identify,get actor(){return live?.actor || 'Furtiu';},get current(){return live;}};
})();
