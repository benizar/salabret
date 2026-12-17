import {devicePresentation} from './device.mjs';

/** Present saved execution settings and serialize only the values the engine accepts. */
export function runOptions(form, summary, deviceNames) {
  const {device, prepare_only:mode, gallery_enabled:gallery, visual_limit:limit} = form.elements;
  const prepareOnly = () => mode.value === 'true';

  function summaryItem(label, title, detail) {
    const item = document.createElement('div'); item.className = 'execution-plan-item';
    for (const [tag, value] of [['span', label], ['b', title], ['small', detail]]) {
      const el = document.createElement(tag); el.textContent = value; item.append(el);
    }
    return item;
  }

  return {
    load(run = {}) {
      device.value = run.device || 'auto'; mode.value = String(Boolean(run.prepare_only));
      gallery.checked = run.visual_limit !== 0; limit.value = run.visual_limit || limit.defaultValue;
    },
    payload: () => ({device:device.value, prepare_only:prepareOnly(), visual_limit:gallery.checked ? limit.value : 0}),
    refresh(readOnly, cuda) {
      const hw = devicePresentation(device.value, cuda, readOnly);
      device.hidden = !hw.choose; device.disabled ||= !hw.choose;
      const label = form.querySelector('#device-summary');
      label.textContent = hw.status === 'recorded' ? `${deviceNames.recorded}: ${deviceNames[device.value] || device.value}.` : deviceNames[hw.status];
      label.hidden = !label.textContent; form.querySelector('#use-cpu').hidden = !hw.adapt;
      // The form already applies execution/readonly locks. Keep the cap in place when off.
      limit.disabled = gallery.disabled || !gallery.checked;
    },
    describe(models) {
      const labels = models.map(m => m.label), probe = prepareOnly();
      summary.replaceChildren(
        summaryItem('Models actius', probe ? 'Cap en inferència' : `${labels.length} model${labels.length === 1 ? '' : 's'}`,
          probe ? 'Es prepararan les imatges, el context i els xips.' : labels.join(' · ') || 'Cap model configurat'),
        summaryItem('Revisió', probe ? 'Sense màscares' : 'Màscares candidates', probe
          ? 'Per generar màscares després de la prova, crea una nova calada amb inferència.'
          : 'Si n’hi ha, passaran a revisió independent. La confiança només n’ordena la prioritat.'));
    },
  };
}
