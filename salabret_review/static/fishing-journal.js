import {loadMessages} from './i18n.mjs';

/** Mount the shared, vertical journal only in the local workbench. */
export function mountFishingJournal(button, projectSlug, actions) {
  let loading, mounted, activeSlug;
  const localProject = () => {
    const slug = projectSlug();
    return slug && !slug.startsWith('external:') ? slug : '';
  };
  async function request(url, options = {}) {
    const headers = options.method
      ? await window.SalabretSession.headers(localProject()) : {};
    const response = await fetch(url, {...options, headers});
    const data = await response.json();
    if (!response.ok) throw Error(data.detail || response.statusText);
    return data;
  }
  async function mount() {
    const [module, html, messages] = await Promise.all([
      import('/web-static/panels/activity.js'),
      fetch('/web-static/panels/activity.html').then(response => response.text()),
      loadMessages(new URL('/web-static/locales/', location.origin)),
    ]);
    const template = document.createElement('template');
    template.innerHTML = html;
    const panel = template.content.querySelector('#project-trace');
    actions.root.append(panel);
    return {panel, update: module.activityPanel(request, messages.activity)};
  }
  button.hidden = false;
  document.addEventListener('project-session-changed', () => {
    if (mounted && actions.isActive(mounted.panel) && activeSlug !== window.SalabretSession.current?.slug) {
      actions.close(false);
    }
  });
  button.onclick = async () => {
    if (mounted && actions.isActive(mounted.panel)) { actions.close(); return; }
    const slug = localProject();
    activeSlug = slug || undefined;
    button.disabled = true;
    try {
      mounted = await (loading ||= mount());
      actions.open(mounted.panel, button);
      if (!slug) {
        await mounted.update(null);
        mounted.panel.querySelector('#activity-message').textContent = 'Obri una campanya per consultar el quadern.';
        return;
      }
      const calades = await request(`/api/control/projects/${encodeURIComponent(slug)}/calades`);
      if (slug === localProject()) await mounted.update({slug, calades}, new URLSearchParams(location.search).get('calada'));
    } catch (error) {
      if (mounted) mounted.panel.querySelector('#activity-message').textContent = error.message;
      else { loading = null; button.title = error.message; }
    } finally { button.disabled = false; }
  };
}
