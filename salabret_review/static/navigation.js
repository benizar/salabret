import {mountActionDock, mountGuide} from './workspace-docs.js';
import {workspaceActions} from './workspace-actions.js';
import {loadMessages} from './i18n.mjs';
import {mountReferenceMaps} from './reference-maps.js';
import {mountProjectPeople} from './project-people.js';
import {mountTooltips} from './tooltips.js';
import {mountFishingJournal} from './fishing-journal.js';

// Number the workflow itself; section numbers inside a view start anew.
(async () => {
  const ns = 'http://www.w3.org/2000/svg';
  function decorate() {
    for (const el of document.querySelectorAll('.project-tools :is(a,button), .tool-navigation a, .tool-ribbon [data-icon]')) {
      if (el.id === 'save-project') continue; // Its glyph follows the saved/edited state.
      if (el.dataset.feather) continue;
      const path = el.getAttribute('href') || '';
      const name = el.dataset.icon || (el.closest('.project-tools')
        ? (el.id === 'new-project' || path.includes('action=new') ? 'file-plus' : el.id === 'import-project' || path.includes('action=import') ? 'download' : el.id === 'duplicate-project' ? 'copy' : 'folder')
         : ({'/projects':'folder','/segment':'play','/review':'check-square','/analysis':'bar-chart-2','/export':'upload'})[el.dataset.stage ? `/${el.dataset.stage}` : path.split('?')[0]]);
      if (!name) continue;
      el.dataset.feather = name;
      el.querySelector('svg')?.remove();
      if (el.closest('.project-tools')) for (const node of [...el.childNodes]) if (node.nodeType === Node.TEXT_NODE) node.remove();
      const svg = document.createElementNS(ns,'svg'), use = document.createElementNS(ns,'use');
      svg.setAttribute('class','feather-action'); svg.setAttribute('aria-hidden','true');
       use.setAttribute('href',`/static/feather.svg#${name}`); svg.append(use); el.prepend(svg);
         if (el.closest('.tool-navigation')) {
           const label = document.createElement('span'); label.className = 'phase-label';
           for (const node of [...el.childNodes]) {
             if (node !== svg && !node.classList?.contains('review-count')) label.append(node);
           }
           el.insertBefore(label, el.querySelector('.review-count'));
           el.title ||= label.textContent.trim();
           const number = document.createElement('span'); number.className = 'phase-number';
           number.textContent = `${[...el.parentElement.querySelectorAll('a')].indexOf(el)+1}.`; el.prepend(number);
       }
    }
  }
  decorate();
  const bar = document.querySelector('.suite-header');
  if (!bar) return;
  new MutationObserver(decorate).observe(bar,{childList:true});
  async function asset(path) {
    const response = await fetch(new URL(path,import.meta.url));
    if (!response.ok) throw Error(`No es pot carregar ${path}`);
    return response;
  }
  const [html,messages] = await Promise.all([asset('shell.html').then(r=>r.text()),
    loadMessages(new URL('./locales/',import.meta.url))]);
  const template = document.createElement('template'); template.innerHTML = html;
  for (const node of template.content.querySelectorAll('[data-msg]')) node.textContent = messages[node.dataset.msg];
  const about = template.content.querySelector('#about-action');
  const guide = template.content.querySelector('#guide-action');
  const tools = template.content.querySelector('.window-tools');
  for (const button of tools.querySelectorAll('button')) button.title = button.textContent.trim();
  const reviewer = bar.querySelector('#reviewer-menu');
  if (reviewer) tools.prepend(reviewer);
  bar.append(tools);
  if (!document.getElementById('actions-panel')) {
    mountActionDock(template.content.querySelector('#actions-panel'), messages);
  }
  const actions = workspaceActions();
  actions.root.append(about, guide);
  const resources = tools.querySelector('#open-map-resources');
  if (['/projects','/segment','/review','/analysis','/export'].includes(location.pathname)) {
    const dialog = template.content.querySelector('#map-resources');
    const people = template.content.querySelector('#people-action');
    const projectSlug = () => window.SalabretFlow?.projectSlug() || '';
    document.body.append(dialog);
    actions.root.append(people);
    mountReferenceMaps(resources, dialog, projectSlug);
    mountProjectPeople(tools.querySelector('#open-people'), people, projectSlug, messages.team, actions);
    mountFishingJournal(tools.querySelector('#open-journal'), projectSlug, actions);
  }
  mountTooltips();
  const info = tools.querySelector('.about-trigger');
  info.onclick = () => {
    if (actions.isActive(about) && !actions.root.hidden) actions.close();
    else actions.open(about, info);
  };
  mountGuide(tools.querySelector('#open-guide'), guide, messages, actions);
})();
