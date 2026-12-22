/** Render pointer and keyboard tooltips inside the page, including embedded browsers. */
export function mountTooltips() {
  const selector = '.suite-header :is(button,a,select), .tool-ribbon button, '
    + '.map-shell :is(button,select[title],.leaflet-bar a,.leaflet-control-layers-toggle,.pane-splitter), '
    + '#geometry-tools :is(button,input[title]), .workspace-actions .actions-close';
  const tip = document.createElement('div');
  tip.className = 'action-tooltip';
  tip.setAttribute('role', 'tooltip');
  tip.id = 'action-tooltip';
  tip.hidden = true;
  document.body.append(tip);
  let active, oldDescription;

  function hide() {
    if (active) {
      if (oldDescription) active.setAttribute('aria-describedby', oldDescription);
      else active.removeAttribute('aria-describedby');
    }
    active = null;
    tip.hidden = true;
  }

  function show(control) {
    if (!control || control === active) return;
    hide();
    const label = control.querySelector('.phase-label')?.textContent.trim()
      || control.getAttribute('aria-label') || control.querySelector(':scope > span')?.textContent.trim();
    const text = control.getAttribute('aria-disabled') === 'true' && label && control.title
      ? `${label} · ${control.title}` : control.title || label;
    if (!text) return;
    active = control;
    oldDescription = active.getAttribute('aria-describedby');
    active.setAttribute('aria-describedby', [oldDescription, tip.id].filter(Boolean).join(' '));
    tip.textContent = text;
    tip.hidden = false;
    const target = active.getBoundingClientRect();
    const {width, height} = tip.getBoundingClientRect();
    tip.style.left = `${Math.max(4, Math.min(innerWidth - width - 4, target.left + (target.width - width) / 2))}px`;
    const below = target.bottom + 5;
    tip.style.top = `${below + height + 4 <= innerHeight ? below : Math.max(4, target.top - height - 5)}px`;
  }

  document.addEventListener('pointerover', event => {
    if (event.pointerType !== 'touch') show(event.target.closest?.(selector));
  });
  document.addEventListener('pointerout', event => {
    if (active?.contains(event.target) && !(event.relatedTarget instanceof Node && active.contains(event.relatedTarget))) hide();
  });
  document.addEventListener('focusin', event => {
    if (event.target.matches(':focus-visible')) show(event.target.closest(selector));
  });
  document.addEventListener('focusout', hide);
  document.addEventListener('pointerdown', hide);
  document.addEventListener('scroll', hide, true);
  window.addEventListener('resize', hide);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') hide();
  });
}
