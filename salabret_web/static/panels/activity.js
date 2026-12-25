/** Load the project journal on demand; editing a session never dirties the project form. */
export function activityPanel(api, text) {
  const el = id => document.getElementById(id), session = window.SalabretSession;
  const panel = el('project-trace'), history = el('activity-history');
  const filter = el('activity-filter'), body = el('activity-events');
  const plan = el('receipt-plan');
  let project = null, next = null, revision = 0, verification = 0;
  async function load(append=false) {
    if (!project || panel.hidden || history.hidden) return;
    const ticket = ++revision, params = new URLSearchParams({session_id:filter.value,limit:30});
    if (append && next) params.set('before',next);
    try {
      const data = await api(`/api/control/projects/${encodeURIComponent(project.slug)}/activity?${params}`);
      if (ticket !== revision) return;
      if (!append) {
        const selected = filter.value; body.replaceChildren();
        filter.replaceChildren(new Option('Totes les sessions',''),...data.sessions.map(s => new Option(
          `${s.actor} · ${new Date(s.started_at).toLocaleString('ca')} · ${s.id.slice(0,8)}${s.ended_at ? ' · tancada' : ''}`,s.id)));
        filter.value = selected;
        const entry = data.sessions.find(s=>s.id===selected);
        el('session-dates').textContent = entry ? `Última activitat: ${new Date(entry.last_at).toLocaleString('ca')}${entry.ended_at ? ' · Fi: '+new Date(entry.ended_at).toLocaleString('ca') : ''}` : '';
      }
      for (const e of data.events) {
        const row = document.createElement('li');
        const title = document.createElement('strong'), time = document.createElement('time');
        const author = document.createElement('small'), reference = document.createElement('small');
        title.textContent = text.actions[e.action] || e.action;
        time.dateTime = e.at;
        time.textContent = new Date(e.at).toLocaleString('ca');
        author.textContent = [e.actor || 'No registrat', e.session_id?.slice(0, 8)].filter(Boolean).join(' · ');
        reference.textContent = [text.phases[e.phase] || e.phase, e.calada, e.ref].filter(Boolean).join(' · ');
        row.append(title, time, author, reference);
        body.append(row);
      }
      next = data.next; el('more-activity').hidden = !next;
      el('activity-message').textContent = body.childElementCount ? '' : 'Encara no hi ha activitat registrada.';
    } catch (error) {if (ticket === revision) el('activity-message').textContent = error.message;}
  }
  for (const showHistory of [true, false]) {
    el(showHistory ? 'journal-history' : 'journal-receipts').onclick = () => {
      history.hidden = !showHistory;
      el('activity-verification').hidden = showHistory;
      el('journal-history').setAttribute('aria-pressed', String(showHistory));
      el('journal-receipts').setAttribute('aria-pressed', String(!showHistory));
      el('activity-message').textContent = '';
      if (showHistory) load();
    };
  }
  filter.onchange = () => load();
  el('refresh-activity').onclick = () => load(); el('more-activity').onclick = () => load(true);
  el('verify-inputs').onclick = async () => {
    const ticket = ++verification; const button = el('verify-inputs'); button.disabled = true;
    el('receipt-status').textContent = 'Verificant el contingut des de les fonts…';
    el('receipt-digests').replaceChildren();
    try {
      const r = await api(`/api/control/projects/${encodeURIComponent(project.slug)}/verify-inputs?` + new URLSearchParams({calada:plan.value}),{method:'POST'});
      if (ticket === verification) {
        const summary = r.vectors || r.inventories || r.windows
          ? `Vectors verificats: ${r.vectors} · Inventaris VRT: ${r.inventories} · Finestres RGB: ${r.windows}.`
          : 'No hi ha empremtes desades per verificar.';
        el('receipt-status').textContent = `${summary} Finestres històriques sense empremta de píxels: ${r.unrecorded}.`;
        for (const d of r.digests) {
          const label = document.createElement('dt'), value = document.createElement('dd');
          label.textContent = d.file; value.textContent = `SHA-256: ${d.sha256}${d.inventory_sha256 ? ' · Inventari: '+d.inventory_sha256 : ''}`;
          el('receipt-digests').append(label,value);
        }
      }
      await load();
    } catch(error) {if (ticket === verification) el('receipt-status').textContent = error.message;}
    finally {if (ticket === verification) button.disabled = false;}
  };
  plan.onchange = () => {++verification; el('verify-inputs').disabled=false; el('receipt-status').textContent='';el('receipt-digests').replaceChildren();};
  document.addEventListener('project-session-changed', () => load());
  return async (owner, calada) => {
    project = owner; ++revision; ++verification; next = null; filter.replaceChildren(); body.replaceChildren();
    const plans = owner?.calades || [];
    plan.replaceChildren(...(plans.some(p => p.calada_id === 'inicial') ? [] : [new Option('Dades de la campanya','inicial')]),
      ...plans.map(p => new Option(p.calada_name,p.calada_id)));
    plan.value = calada || 'inicial'; plan.onchange();
    try { await session.enter(owner?.slug); await load(); }
    catch(error) {el('activity-message').textContent = error.message;}
  };
}
