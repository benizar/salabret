// Keep a single set of form fields when switching between desktop and laptop.
(() => {
  const compact = matchMedia('(max-width: 1440px), (max-height: 820px)');
  const form = document.getElementById('project-form');
  for (const section of form.querySelectorAll('.inference-section')) {
    const heading = section.querySelector('h3');
    const fields = document.createElement('div');
    fields.append(...Array.from(section.children).filter(el => el !== heading && !el.classList.contains('context-hint')));
    const dialog = document.createElement('dialog');
    dialog.className = 'calada-detail';
    dialog.id = 'crop-settings';
    dialog.setAttribute('aria-label', heading.textContent.trim());
    const open = document.createElement('button'), close = document.createElement('button');
    for (const button of [open,close]) {
      button.type = 'button'; button.className = 'button compact'; button.dataset.viewControl = '';
    }
    close.textContent = 'Fet';
    open.setAttribute('aria-haspopup','dialog'); open.setAttribute('aria-controls',dialog.id);
    const title = document.createElement('h2'); title.textContent = heading.textContent;
    const bar = document.createElement('header'); bar.append(title,close); dialog.append(bar);
    section.append(fields, open, dialog);
    open.onclick = () => dialog.showModal(); close.onclick = () => dialog.close();
    function summary() {
      open.textContent = `Context: ${form.elements.context_size_m.value} m · Ajusta…`;
    }
    function layout() {
      const useModal = compact.matches;
      if (!useModal && dialog.open) dialog.close();
      open.hidden = !useModal;
      if (useModal) dialog.append(fields); else section.insertBefore(fields, open);
      summary();
    }
    fields.addEventListener('input', summary);
    form.addEventListener('calada-refreshed', summary);
    compact.addEventListener('change', layout); layout();
  }
  let sheetNumber = 0;
  function modalDetails(details) {
    const summary = details.querySelector(':scope > summary');
    if (!summary) return;
    const wrapper = document.createElement('div'), trigger = document.createElement('button');
    wrapper.className = details.className; wrapper.hidden = details.hidden;
    const dialog = document.createElement('dialog'), bar = document.createElement('header');
    const title = document.createElement('h2'), close = document.createElement('button');
    const text = summary.textContent.trim(); title.textContent = text; trigger.textContent = text + '…';
    if (details.closest('.model-config-card')) {
      trigger.innerHTML = '<svg class="ui-icon" aria-hidden="true"><use href="/static/workbench.svg#info"></use></svg>';
      trigger.title = text; trigger.setAttribute('aria-label', text);
    }
    dialog.className = 'calada-detail'; dialog.setAttribute('aria-label', text);
    dialog.id = `calada-sheet-${++sheetNumber}`;
    trigger.setAttribute('aria-haspopup','dialog'); trigger.setAttribute('aria-controls',dialog.id); close.textContent = 'Fet';
    for (const b of [trigger,close]) { b.type = 'button'; b.className = 'button compact'; b.dataset.viewControl = ''; }
    bar.append(title,close); dialog.append(bar,...[...details.childNodes].filter(n=>n!==summary));
    wrapper.append(trigger,dialog); details.replaceWith(wrapper);
    trigger.onclick = () => dialog.showModal(); close.onclick = () => dialog.close();
  }
  function convert() { form.querySelectorAll('details').forEach(modalDetails); }
  convert(); form.addEventListener('model-controls-rendered', convert);
})();
