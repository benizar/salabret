// Shared by the unified windows. Stage grants come from the selected result,
// never from a previous page, another project's workspace or a saved draft.
(() => {
  let context = '', ticket = 0, current = null, timer = null;
  let editorLinks = {};
  const stages = ['projects','segment','review','analysis','export'];
  function projectSlug() {
    const project = editorLinks.projectSlug ?? current?.project ?? '';
    return project.startsWith('external:') ? '' : project;
  }

  function apply(state, reason = 'Cal acabar la inferència abans de revisar.') {
    const previousProject = projectSlug();
    current = state;
    if (previousProject !== projectSlug()) window.dispatchEvent(new Event('salabret:project-changed'));
    for (const link of document.querySelectorAll('.tool-navigation a')) {
      const stage = link.dataset.stage || (link.getAttribute('href') || '').split('?')[0].slice(1);
      if (!stages.includes(stage)) continue;
      link.dataset.stage = stage;
      const projectUrl = editorLinks.projectUrl || state?.project_url || '/projects';
      const planUrl = editorLinks.planUrl || state?.segment_url;
      const allowed = stage === 'projects' || (stage === 'segment' ? !!planUrl : Boolean(state?.[stage]));
      if (allowed) {
        link.href = stage === 'projects' ? projectUrl : stage === 'segment' ? planUrl : `/${stage}?${state.params}`;
        link.removeAttribute('aria-disabled');
        const label = link.querySelector('.phase-label') || link;
        link.title = label.textContent.trim();
      } else {
        link.removeAttribute('href'); link.setAttribute('role','link'); link.tabIndex = 0;
        link.setAttribute('aria-disabled','true'); link.title = stage === 'segment' ? 'Obri i desa les dades de la campanya abans de preparar una eixida.' : state?.reasons?.[stage] || reason;
      }
    }
    window.showReviewCount?.(state?.review ? state.workspace_id : null);
    const completion = document.getElementById('review-complete');
    if (completion) completion.hidden = !state?.review_complete;
    if (!['/projects','/segment'].includes(location.pathname) && state) {
      const project = document.getElementById('status-project-name');
      const run = document.getElementById('status-calada-name');
      if (project) project.textContent = state.project_name;
      if (run) run.textContent = state.calada_name;
      document.title = `Salabret · ${state.project_name} · ${state.calada_name}`;
    }
  }
  async function refresh() {
    if (!context) return null;
    const seq = ++ticket;
    try {
      const response = await fetch('/api/control/workflow?' + context, {cache:'no-store'});
      if (!response.ok) throw Error();
      const state = await response.json();
      if (seq !== ticket) return null;
      apply(state);
      const stage = location.pathname.slice(1);
      if (['review','analysis','export'].includes(stage) && !state[stage]) location.replace(location.href);
      return state;
    } catch { if (seq === ticket) apply(null, 'No s’ha pogut verificar l’estat de l’eixida.'); return null; }
  }
  function set(query, reason, links = {}) {
    const previousProject = projectSlug();
    editorLinks = links;
    if (previousProject !== projectSlug()) window.dispatchEvent(new Event('salabret:project-changed'));
    if (context === query && query) return;
    context = query; ++ticket; clearInterval(timer); apply(null, reason);
    if (query) { refresh(); timer = setInterval(() => { if (!document.hidden) refresh(); }, 6000); }
  }
  async function open() {
    context = location.search.slice(1); apply(null);
    clearInterval(timer); timer = setInterval(() => { if (!document.hidden) refresh(); }, 6000);
    const state = await refresh();
    if (state?.params) {
      await window.SalabretSession.enter(state.project);
      const url = new URL(location.href), blocked = url.searchParams.get('blocked'), compare = url.searchParams.get('compare');
      url.search = state.params; context = state.params;
      if (compare) url.searchParams.set('compare',compare);
      if (blocked && state.reasons[blocked]) document.getElementById('phase-message').textContent = state.reasons[blocked];
      history.replaceState(null,'',url);
    }
    return state;
  }
  function intercept(e) {
    const link = e.target.closest('.tool-navigation a');
    if (!link || (e.type === 'keydown' && !['Enter',' '].includes(e.key))) return;
    if (link.getAttribute('aria-disabled') === 'true' || link.hasAttribute('aria-current')) {
      e.preventDefault();
      const message = document.getElementById('project-message') || document.getElementById('phase-message');
      if (message && link.title) message.textContent = link.title;
    }
  }
  document.addEventListener('click', intercept);
  document.addEventListener('keydown', intercept);
  window.addEventListener('focus', refresh);
  async function people(project='') {
    const response = await fetch('/api/control/people?' + new URLSearchParams({project}),{cache:'no-store'});
    if (!response.ok) throw Error(response.statusText);
    return response.json();
  }
  window.SalabretFlow = {open, set, refresh, people, projectSlug, get current(){return current;}};
})();
