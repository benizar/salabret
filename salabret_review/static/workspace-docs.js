import {splitter} from './split-pane.js';

/** Keep the right dock and tool ribbon resizable in the main workflow. */
export function mountActionDock(pane, messages) {
  const row = document.querySelector('.documented-workspace');
  if (!row) return;
  const width = () => row.clientWidth;
  const resizeActions = splitter({panel:pane,label:messages.resizeActions,side:-1,key:'salabret:help-width',
    preferred:() => width()*.18,
    limits:() => [224,Math.min(512,width()*.38)],
    apply:n => row.style.setProperty('--actions-width',`${n}px`)});
  resizeActions.bar.classList.add('actions-splitter');
  const ribbon = row.querySelector('.tool-ribbon');
  let resizeTools;
  if (ribbon) {
    ribbon.id = 'tool-ribbon';
    resizeTools = splitter({panel:ribbon,label:messages.resizeTools,side:1,key:'salabret:tools-width',
      preferred:() => width() <= 1100 ? 64 : Math.min(196, Math.max(148,width()*.12)),
      limits:() => [width() <= 1100 ? 54 : 128,Math.min(320, Math.max(64,width() - 220))],
      apply:n => row.style.setProperty('--ribbon-width',`${n}px`)});
    ribbon.after(resizeTools.bar);
  }
  row.append(resizeActions.bar, pane);
  row.classList.add('split-ready');
  const layout = () => {
    resizeTools?.layout();
    resizeActions.layout();
  };
  new ResizeObserver(layout).observe(row);
  layout();
}

export function mountGuide(open, guide, messages, actions) {
  const view = location.pathname.slice(1);
  const [name, sections] = messages.guides[view] || messages.guides.review;
  const title = document.createElement('h2'), list = document.createElement('ol');
  title.tabIndex = -1;
  title.textContent = `${messages.help}: ${name}`;
  guide.append(title,list);
  for (const [label,...paragraphs] of sections) {
    const item = document.createElement('li'), heading = document.createElement('h3');
    heading.textContent = label; item.append(heading);
    for (const text of paragraphs) { const p = document.createElement('p'); p.textContent = text; item.append(p); }
    list.append(item);
  }
  open.onclick = () => {
    if (actions.isActive(guide) && !actions.root.hidden) actions.close();
    else actions.open(guide, open);
  };
}
