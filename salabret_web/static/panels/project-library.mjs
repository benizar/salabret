const basename = path => String(path || '').split('/').filter(Boolean).pop() || '';
const join = (...values) => values.filter(v => v !== '' && v != null).join(' · ');
const normal = value => String(value).normalize('NFD').replace(/\p{M}/gu,'').toLocaleLowerCase();

/** Describe the persisted sample, not the number of records in its input layer. */
export function selectionLabel(plan, text) {
  const s = plan.selection || {}, filters = Object.entries(s.filters || {});
  const area = s.region ? `${text.region} ${s.region.crs || ''} [${s.region.bbox?.join?.(', ') || '—'}]` : '';
  const rule = filters.map(([name,v]) => `${name} ${v && typeof v === 'object' ? `${v.operator} ${v.value}` : `= ${v}`}`).join(', ');
  const fids = s.source_fids || [];
  const ids = fids.length ? `${fids.length} FID: ${fids.slice(0,4).join(', ')}${fids.length>4 ? '…' : ''}` : '';
  const n = s.count != null ? join(`${text.upTo} ${s.count}`,ids) : ids || (area || rule ? text.filtered : text.all);
  const strategy = s.count != null && !s.source_fids?.length ? text[s.strategy || 'source_order'] : '';
  const random = strategy && s.strategy === 'random';
  return join(n,strategy,random ? `${text.randomSeed} ${s.random_seed ?? 0}` : '',random && s.stratify_by ? s.stratify_by : '',area,rule);
}

function node(tag, value) {const el = document.createElement(tag); el.textContent = value; return el;}

export function projectLibrary(dialog, text, openProject, stateLabel) {
  const body = dialog.querySelector('tbody'), search = dialog.querySelector('input[type=search]');
  const empty = dialog.querySelector('#library-empty'), external = dialog.querySelector('#external-library');
  const columns = [...dialog.querySelectorAll('thead th')].map(th=>th.textContent);
  let rows = [];

  function projectRow(p) {
    const row = document.createElement('tr'); row.dataset.project = p.slug;
    function cell(title, description, kind, path) {
      const td = row.insertCell(); td.dataset.label = columns[row.cells.length-1];
      if (kind) td.dataset.source = kind;
      if (path) td.title = path;
      if (title) td.append(node('b',title));
      if (description) td.append(node('small',description));
      return td;
    }
    const identity = cell();
    const button = node('button',p.name || p.slug); button.type = 'button'; button.className = 'library-name';
    button.setAttribute('aria-label',`${text.open}: ${p.name || p.slug} (${p.slug})`);
    identity.append(button,node('code',p.slug)); if (p.description) identity.append(node('small',p.description));
    if (p.team?.length) identity.append(node('small',`${text.people}: ${p.team.join(' · ')}`));
    const meta = p.input_metadata || {}, seeds = meta.seed_sources || {}, img = p.imagery || {};
    const format = n => Number.isSafeInteger(n) ? `${n.toLocaleString(document.documentElement.lang)} ${n === 1 ? text.record : text.records}` : '';
    cell(p.source?.layer || text.unknown,join(basename(p.source?.path),format(seeds.feature_count),p.source?.crs,seeds.municipality), 'seeds',p.source?.path);
    const files = img.folders || [], edition = join(img.provider,img.year);
    const imageryAccess = files.length ? text.local : img.service_url ? 'WMS' : '';
    cell(edition || img.source || text.unknown,join(imageryAccess,img.product || basename(files[0]) || img.layer,
      files.length && img.product !== basename(files[0]) ? basename(files[0]) : '',img.resolution_m && `${img.resolution_m} m/px`,img.area_sources?.length ? text.areaCopy : ''), 'imagery',files.join('\n') || img.service_url);
    const ctx = p.context_source_type === 'extent_local' || p.context_source_type === 'extent_wfs' ? p.parcels : p.spatial_context?.source;
    const cm = meta.context_sources || {}, enabled = p.context_source_type && p.context_source_type !== 'disabled';
    cell(enabled ? cm.id || ctx?.layer || ctx?.type_name || text.context : text.noContext,
      enabled ? join(basename(ctx?.path) || ctx?.service_url,cm.municipality,format(cm.feature_count)) : '', 'context',enabled ? ctx?.path : '');
    const plans = cell();
    if (!p.calades.length) plans.append(node('b',text.noPlans),node('small',`${text.initial}: ${selectionLabel(p,text)}`));
    for (const plan of p.calades) {
      const a = node('a',plan.calada_name || plan.calada_id);
      a.title = `${text.plan}: ${plan.calada_id}`;
      a.href = '/segment?' + new URLSearchParams({project:p.slug,calada:plan.calada_id,reopen:'1'});
      const selected = plan.execution?.selection?.selected_seed_count;
      plans.append(a,node('small',selectionLabel(plan,text)),node('small',join(stateLabel(plan),Number.isSafeInteger(selected) ? `${text.processed}: ${selected.toLocaleString(document.documentElement.lang)}` : '')));
    }
    row.onclick = async e => { if (!e.target.closest('a') && await openProject(p)) dialog.close(); };
    return {row, terms:normal([row.textContent,p.source?.path,files.join(' '),ctx?.path,...(p.team || [])].join(' '))};
  }
  function filter() {
    const query = normal(search.value.trim()); let visible = 0;
    for (const {row,terms} of rows) {row.hidden = !terms.includes(query); if (!row.hidden) visible++;}
    empty.hidden = visible > 0; empty.textContent = rows.length ? text.noMatches : text.empty;
  }
  search.oninput = search.onchange = filter;
  return (catalog,active) => {
    rows = catalog.projects.map(projectRow);
    for (const {row} of rows) if (row.dataset.project === active) row.classList.add('current-project');
    body.replaceChildren(...rows.map(r=>r.row)); search.value = ''; filter();
    external.open = false; external.hidden = !catalog.external_workspaces.length;
    external.querySelector('ul').replaceChildren(...catalog.external_workspaces.map(w => {
      const li = document.createElement('li'), a = node('a',w.label);
      a.href = '/review?' + new URLSearchParams({project:`external:${w.workspace_id}`}); li.append(a); return li;
    }));
    dialog.showModal(); search.focus();
  };
}
