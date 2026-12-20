import {splitter} from './split-pane.js';

export function mountGuide(open, drawer, messages) {
  const row = document.querySelector('.documented-workspace');
  const view = location.pathname.slice(1);
  const [name, sections] = messages.guides[row || view === 'segment' ? view : 'review'];
  const small = matchMedia('(max-width: 1280px), (max-height: 620px)');
  const scroll = drawer.querySelector('.guide-scroll');
  const header = open.closest('.suite-header');
  const title = document.createElement('h2'), list = document.createElement('ol');
  title.textContent = messages.guideTitle; scroll.append(title,list);
  for (const [label,...paragraphs] of sections) {
    const item = document.createElement('li'), heading = document.createElement('h3');
    heading.textContent = label; item.append(heading);
    for (const text of paragraphs) { const p = document.createElement('p'); p.textContent = text; item.append(p); }
    list.append(item);
  }
  const pane = document.createElement('aside'); pane.className = 'guide-dock'; pane.id = 'guide-dock';
  for (const el of [drawer,pane]) el.setAttribute('aria-label',`${messages.help}: ${name}`);
  const overlay = () => !row || small.matches;
  const drawerOpen = () => drawer.matches(':popover-open');
  const width = () => row?.clientWidth || document.documentElement.clientWidth;
  let dockOpen = true;
  const resizeHelp = splitter({panel:pane,label:messages.resizeHelp,side:-1,key:'salabret:help-width',
    preferred:() => overlay() ? 375 : width()*.18,
    limits:() => overlay() ? [Math.min(232,width()*.72),Math.max(240,width()-20)] : [224,Math.min(512,width()*.36)],
    apply:n => (overlay() ? drawer : row).style.setProperty('--guide-width',`${n}px`)});
  let resizeTools;
  if (row) {
    const ribbon = row.querySelector('.tool-ribbon'); ribbon.id = 'tool-ribbon';
    resizeTools = splitter({panel:ribbon,label:messages.resizeTools,side:1,key:'salabret:tools-width',
      preferred:() => width() <= 1100 ? 64 : Math.min(196, Math.max(148,width()*.12)),
      limits:() => [width() <= 1100 ? 54 : 128,Math.min(320, Math.max(64,width() - 220))],
      apply:n => row.style.setProperty('--ribbon-width',`${n}px`)});
    ribbon.after(resizeTools.bar); row.append(pane); row.classList.add('split-ready');
  }
  function layout() {
    const floating = overlay(), visible = !floating && dockOpen;
    if (!floating && drawerOpen()) drawer.hidePopover();
    pane.hidden = !visible; row?.classList.toggle('overlay-guide', !visible);
    (floating ? drawer : pane).append(scroll);
    if (floating) drawer.prepend(resizeHelp.bar); else pane.before(resizeHelp.bar);
    resizeHelp.bar.hidden = !floating && !visible;
    resizeHelp.bar.setAttribute('aria-controls',floating ? drawer.id : pane.id);
    open.setAttribute('aria-controls',floating ? drawer.id : pane.id);
    if (floating) {
      open.setAttribute('aria-haspopup','dialog'); open.setAttribute('popovertarget',drawer.id);
    } else { open.removeAttribute('aria-haspopup'); open.removeAttribute('popovertarget'); }
    open.setAttribute('aria-expanded',String(floating ? drawerOpen() : visible));
    resizeTools?.layout(); resizeHelp.layout();
  }
  open.onclick = () => {
    if (!overlay()) { dockOpen = !dockOpen; layout(); }
  };
  const positionDrawer = () => drawer.style.setProperty('--guide-top',`${Math.max(0,header.getBoundingClientRect().bottom)}px`);
  drawer.addEventListener('beforetoggle',event => { if (event.newState === 'open') positionDrawer(); });
  drawer.addEventListener('toggle', () => {
    open.setAttribute('aria-expanded',String(overlay() ? drawerOpen() : dockOpen));
    if (drawerOpen()) scroll.focus({preventScroll:true});
  });
  new ResizeObserver(positionDrawer).observe(header);
  small.addEventListener('change',layout);
  new ResizeObserver(() => { resizeTools?.layout(); resizeHelp.layout(); }).observe(row || document.documentElement);
  layout();
}
