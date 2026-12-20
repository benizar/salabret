import {mountGuide} from './workspace-docs.js';
import {loadMessages} from './i18n.mjs';
import {mountReferenceMaps} from './reference-maps.js';
import {mountTooltips} from './tooltips.js';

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
  const about = template.content.querySelector('#about-dialog');
  const drawer = template.content.querySelector('#workspace-guide');
  const tools = template.content.querySelector('.window-tools');
  for (const button of tools.querySelectorAll('button')) button.title = button.textContent.trim();
  const reviewer = bar.querySelector('#reviewer-menu');
  if (reviewer) tools.prepend(reviewer);
  bar.append(tools); document.body.append(about,drawer);
  const resources = tools.querySelector('#open-map-resources');
  if (['/projects','/segment','/analysis','/export'].includes(location.pathname)) {
    const dialog = template.content.querySelector('#map-resources');
    document.body.append(dialog);
    resources.hidden = false;
    mountReferenceMaps(resources, dialog);
  }
  mountTooltips();
  tools.querySelector('.about-trigger').onclick = () => about.showModal();
  // WebKit versions without dialog.closedBy still get native Escape/focus
  // handling. Only a press and release on the backdrop is an outside click.
  if (!('closedBy' in about)) {
    function onBackdrop(event) {
      const {left,right,top,bottom} = about.getBoundingClientRect();
      return event.target === about && (event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom);
    }
    let startedOutside = false;
    about.onpointerdown = e => { startedOutside = e.button === 0 && onBackdrop(e); };
    about.onclick = e => { if (startedOutside && onBackdrop(e)) about.close(); startedOutside = false; };
    about.onpointercancel = about.onclose = () => { startedOutside = false; };
  }
  mountGuide(tools.querySelector('#open-guide'),drawer,messages);
})();
