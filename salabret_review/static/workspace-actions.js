/** Share one inline action at a time, keeping the main workspace interactive. */
let controller;

export function workspaceActions() {
  if (controller) return controller;
  const root = document.getElementById('actions-panel');
  const empty = root.querySelector('.actions-idle');
  const dismiss = root.querySelector('.actions-close');
  const tab = document.getElementById('actions-tab');
  let active;

  function close(restoreFocus = true) {
    if (!active) return;
    const {section, trigger, onClose} = active;
    active = undefined;
    section.hidden = dismiss.hidden = true;
    empty.hidden = false;
    trigger?.setAttribute('aria-expanded', 'false');
    root.classList.remove('has-action');
    onClose?.(restoreFocus);
    if (restoreFocus && trigger?.getClientRects().length) trigger.focus({preventScroll: true});
  }

  dismiss.onclick = () => close();
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.defaultPrevented || !active
        || document.querySelector('dialog[open]')) return;
    if (root.hidden || !root.contains(event.target) && event.target !== active.trigger) return;
    event.preventDefault();
    if (!active.onEscape?.()) close();
  });
  return controller = {
    root,
    isActive: section => active?.section === section,
    close,
    open(section, trigger, {focus = section.querySelector('h2'), onClose, onEscape} = {}) {
      close(false);
      active = {section, trigger, onClose, onEscape};
      root.classList.add('has-action');
      trigger?.setAttribute('aria-expanded', 'true');
      empty.hidden = true;
      section.hidden = dismiss.hidden = false;
      if (tab) tab.click();
      root.closest('.inspector')?.scrollTo(0, 0);
      root.scrollTop = 0;
      focus?.focus({preventScroll: true});
    },
  };
}
