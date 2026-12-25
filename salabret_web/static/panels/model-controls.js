/** Model cards are projections of the server catalog and the selected plan, not a local model registry. */
export function modelControls(form, catalog, currentPlan, logic, icon) {
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const field = name => form.elements[name];
  const inForm = selector => [...form.querySelectorAll(selector)];
  const profile = m => currentPlan()?.crop_profiles?.[m.name] ?? m.crop_profile;

  function parameters(model) {
    const grid = el('div', null, 'parameter-grid');
    for (const [name, schema] of Object.entries(model.configurable_parameters || {})) {
      const check = schema.type === 'boolean';
      const label = el('label', null, check ? 'check-field parameter-check' : 'field');
      const input = el('input');
      Object.assign(input.dataset, {modelParameter:model.name, parameterName:name, parameterType:schema.type});
      input.type = check ? 'checkbox' : 'number';
      if (check) { input.checked = Boolean(schema.default); label.append(input, schema.label || name); }
      else {
        input.value = schema.default;
        for (const [key, value] of [['min',schema.minimum],['max',schema.maximum],['step',schema.step]]) {
          if (value != null) input[key] = value;
        }
        label.append(el('span', schema.label || name), input);
      }
      grid.append(label);
    }
    return grid;
  }

  function modelCard(model) {
    const proposal = model.kind === 'specialized', name = model.label;
    const card = el('article', null, `model-config-card ${proposal ? 'specialized' : 'zero-shot'}`);
    card.dataset.modelCard = model.name;
    const toggle = el('label', null, 'check-field evidence-toggle'), input = el('input');
    input.type = 'checkbox'; input.dataset[proposal ? 'proposalModel' : 'evidenceModel'] = model.name;
    toggle.append(input, el('span', name, 'model-name'));

    const sheet = el('details'), header = el('header'), title = el('h4', null, 'heading-with-icon');
    title.append(icon('models'), el('span',name));
    const tags = el('div', null, 'model-tags');
    tags.append(el('span',proposal ? 'Propostes especialitzades' : 'Evidència contrastiva','model-tag'),
      el('span',!proposal ? 'Sense màscares' : model.native_masks ? 'Màscares natives' : 'Màscara amb el segmentador configurat','model-tag'));
    if (proposal && Array.isArray(model.provenance?.target_classes)) {
      tags.append(el('span', model.provenance.target_classes.join(', '), 'model-tag'));
    }
    const identity = el('div'); identity.append(title, el('p',model.summary), tags);
    if (model.provenance?.model_card) {
      const origin = el('p'), link = el('a', `Fitxa i procedència · ${model.provenance.publisher}`);
      Object.assign(link,{href:model.provenance.model_card,target:'_blank',rel:'noopener noreferrer'}); origin.append(link);
      const artifact = [model.download?.model_name, model.download?.revision && `revisió ${model.download.revision.slice(0,12)}`];
      identity.append(origin, el('p', artifact.filter(Boolean).join(' · '), 'model-input-note'));
    }
    header.append(identity);
    const note = el('p', null, 'model-input-note'); note.dataset.modelInputNote = model.name;
    sheet.append(el('summary', `Fitxa de ${name}`), header, note, parameters(model));
    card.append(toggle,sheet); return card;
  }

  const selected = () => inForm('[data-proposal-model]:checked, [data-evidence-model]:checked').map(i =>
    catalog().models.find(m => m.name === (i.dataset.proposalModel || i.dataset.evidenceModel))).filter(Boolean);

  function dimensions() {
    const resolution = field('resolution_m').value;
    for (const model of catalog().models) {
      const note = form.querySelector(`[data-model-input-note="${model.name}"]`);
      if (!note) continue;
      const inputs = new Map(inForm(`[data-model-parameter="${model.name}"]`).map(i => [i.dataset.parameterName, i]));
      const pp = model.input_preprocessing || {};
      const shortest = inputs.get(pp.shortest_edge_parameter), longest = inputs.get(pp.longest_edge_parameter);
      if (pp.mode === 'short_long_resize' && shortest && longest) { shortest.max = longest.value; longest.min = shortest.value; }
      const values = Object.fromEntries([...inputs].map(([key,i]) => [key, i.type === 'checkbox' ? i.checked : Number(i.value)]));
      note.textContent = logic.modelInputDescription({...model, crop_profile:profile(model)}, resolution, values);
    }
    const proposals = selected().filter(model => model.kind === 'specialized');
    const grid = logic.contextFootprint(field('context_size_m').value, resolution, proposals.map(profile));
    form.querySelector('#context-footprint').textContent = grid
      ? `Context mínim efectiu: ${grid.metres.toLocaleString('ca')} m → ${grid.pixels.toLocaleString('ca')} × ${grid.pixels.toLocaleString('ca')} px · ${logic.byteSize(grid.rgbBytes)} de RGB de 8 bits.`
      : 'Indica el context mínim i una resolució vàlida per calcular les dimensions.';
  }

  function render() {
    const {models, model_manifests: manifests = []} = catalog();
    const segmenters = manifests.filter(m => m.type === 'segmenter' && m.status === 'ready');
    form.querySelector('#support-segmenter').textContent = segmenters.length ? `Segmentació de propostes sense màscara nativa: ${segmenters.map(m => m.label).join(', ')}.` : '';
    form.querySelector('#planned-models').replaceChildren(...manifests.filter(m => m.status !== 'ready').map(m => {
      const entry = el('p'), link = el('a', m.label);
      Object.assign(link, {href:m.provenance.model_card,target:'_blank',rel:'noopener noreferrer'});
      entry.append(link, ` · Pendent d’integració: ${m.blocking_reason}`); return entry;
    }));
    for (const [target, kind] of [['specialized-models','specialized'],['zero-shot-models','zero_shot']]) {
      form.querySelector(`#${target}`).replaceChildren(...models.filter(m => m.kind === kind).map(modelCard));
    }
    form.dispatchEvent(new Event('model-controls-rendered')); dimensions();
  }

  function setParameterValues(project) {
    for (const input of inForm('[data-model-parameter]')) {
      const {modelParameter: name, parameterName: key} = input.dataset;
      const value = project?.effective_model_settings?.[name]?.parameters?.[key] ?? catalog().models.find(m => m.name === name)?.defaults?.[key];
      if (input.type === 'checkbox') input.checked = Boolean(value); else input.value = value ?? '';
    }
  }
  return {render, selected, dimensions, setParameterValues};
}
