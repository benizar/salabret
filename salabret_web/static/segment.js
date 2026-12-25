import {executionResult} from './panels/execution-result.js';
import {spatialPicker} from './panels/spatial-picker.js';
import {rasterMetadata, vectorMetadata} from './panels/source-metadata.js';
import {byId, iconElement, replaceOptions} from './panels/dom.js';
import {createRegionPicker} from './region-picker.js';
import {formatExtent} from './panels/bbox.mjs';
import {samplePresenter} from './panels/sample.js';
import {runOptions} from './panels/run-options.js';
import {modelControls} from './panels/model-controls.js';
import {vectorSourceSummary} from './panels/vector-source.mjs';
import {projectLibrary} from './panels/project-library.mjs';
import {campaignReview} from './panels/campaign-review.js';
import {crewEditor} from '/static/crew-editor.js';
import {loadMessages} from '/static/i18n.mjs';

const messages = await loadMessages(new URL('./locales/',import.meta.url));

(() => {
  "use strict";

  const segmentLogic = window.SalabretSegmentLogic;
  const projectPage = document.documentElement.dataset.editor === 'project';
  const sessions = window.SalabretSession;
  byId(projectPage ? 'save-plan' : 'save-project').removeAttribute('form');
  const query = new URLSearchParams(location.search);
  document.querySelectorAll('[data-screen]').forEach(el => { el.hidden = el.dataset.screen !== (projectPage ? 'project' : 'plan'); });
  function setBusy(element, busy) {
    element.classList.toggle("busy", busy);
    element.setAttribute("aria-busy", String(busy));
  }

  const ui = {
    form: byId("project-form"),
    editor: byId("editor-panel"),
    empty: byId("empty-panel"),
    danger: byId("danger-panel"),
    openReview: byId("segment-open-review"),
    openAnalysis: byId("segment-open-analysis"),
    message: byId("project-message"),
    preflightGrid: byId("preflight-grid"),
    report: byId("preflight-dialog"),
    openReport: byId("open-preflight"),
    actions: byId("calada-actions"),
    execute: byId("execute-project"),
    resourceDetailDialog: byId("resource-detail-dialog"),
    resourceDetailData: byId("resource-detail-data"),
    seedSelectionDialog: byId("seed-selection-dialog"),
    seedSelectionSummary: byId("seed-selection-summary"),
    executionPlanSummary: byId("execution-plan-summary"),
    executionEstimate: byId("execution-estimate"),
    duplicate: byId("duplicate-project"),
    duplicateDialog: byId("duplicate-dialog"),
    duplicateForm: byId("duplicate-form"),
    duplicateMessage: byId("duplicate-message"),
    save: byId(projectPage ? 'save-project' : 'save-plan'),
    validate: byId("validate-project"),
  };

  const regionPicker = createRegionPicker(ui.form, ui.seedSelectionDialog);
  const picker = spatialPicker({request, onMaps:regionPicker.setMaps, vectorLabels:messages.vectorSource,
    onRaster: (...args) => { useLocalRaster(...args); markDirty(); },
    onVector: (...args) => { useLocalVector(...args); markDirty(); }});
  const runControls = runOptions(ui.form, ui.executionPlanSummary, messages.device);
  const sample = samplePresenter({form:ui.form, dialog:ui.seedSelectionDialog, summary:ui.seedSelectionSummary,
    region:regionPicker, request, reveal:revealControl, text:messages.sample, source:() => {
      const current = !projectPage && selectedProject();
      if (!current) return null;
      const run = current.execution;
      const recorded = run && !run.stale && segmentLogic.isReadOnlyExecution(run) && run.selection?.strategy === 'all'
        ? run.selection.selected_seed_count : null;
      return {url:planRoute('/eligible-seeds'),hash:current.configuration_sha256,recorded};
    }});
  let catalog = { models: [], projects: [], external_workspaces: [] };
  const modelsPanel = modelControls(ui.form, () => catalog, selectedProject, segmentLogic, iconElement);
  const {dimensions:updateChipDimensions, setParameterValues} = modelsPanel;
  let jobs = [];
  let selectedSlug = null;
  let selectedCalada = query.get('calada') || 'inicial';
  let freshPlan = !projectPage && query.has('draft'), starterSlug = '';
  let returnToDraft = projectPage && query.has('draft'), loadedHash = null;
  let editorMode = "edit";
  let dirty = false;
  let preloadedDraft = false;
  // Hidden input.value is also its reset default in HTML. Keep the actual
  // blank template so that Crea does not inherit paths from the previous draft.
  const initialHiddenFields = [...ui.form.querySelectorAll('input[type=hidden]')].map(input => [input, input.value]);
  let preflightReady = false;
  let draftValidated = false;
  // A preflight describes one revision of one form, not the current tab forever.
  let validationRevision = 0;
  let modelControlsReady = false;
  let inputMetadata = {};
  let legacyAuxiliary = false;
  let seedFieldTypes = {};
  let jobsRefreshing = false;
  const renderExecution = executionResult({
    state:() => ({project:selectedProject(), job:latestJob(), active:activeJob(), creating:editorMode === 'create'}),
    modelLabel:name => catalog.models.find(m => m.name === name)?.label || name, executionLabel,
    readLog:id => request(`/api/control/jobs/${id}/log`),
    cancelJob:async id => {await request(`/api/control/jobs/${id}/cancel`, {method:'POST'}); await refreshData({preserveForm:true});},
  });
  const showReviewPlan = projectPage ? campaignReview(request) : () => {};
  const crewToggle = byId('use-crew'), crewPanel = byId('new-crew-roles');
  const crew = crewEditor(crewPanel, markDirty);
  function resetCrew(members) {
    crewToggle.checked = Boolean(members);
    crewPanel.hidden = !crewToggle.checked;
    crew.load({members});
  }
  crewToggle.onchange = () => {
    crewPanel.hidden = !crewToggle.checked;
    if (crewToggle.checked) crewPanel.querySelector('input')?.focus();
    markDirty();
  };
  let peopleTicket = 0;
  function refreshPeople() {
    const slug = selectedSlug || '', ticket = ++peopleTicket;
    function offer(names) {
      byId('launch-team').replaceChildren(...names.map(name=>new Option(name,name)));
    }
    offer(projectContainer()?.team || []);
    window.SalabretFlow.people(slug).then(({names}) => {
      if (ticket === peopleTicket && slug === (selectedSlug || '')) offer(names);
    }).catch(() => {}); // Free text and the saved roster work without suggestions.
  }
  window.addEventListener('salabret:people-changed', () => {
    refreshPeople();
    refreshData({preserveForm: true}).catch(() => {});
  });
  const inspectionTokens = { seeds: 0, context: 0, imagery: 0 };

  const checkLabels = {
    seed_layer: "Capa de punts",
    selection: "Selecció",
    imagery: "Ortofoto",
    geometric_context: "Context espacial",
    crops: "Retalls per model",
    models: "Models",
    vocabulary: "Vocabulari",
    device: "Dispositiu",
    output: "Resultats",
  };

  async function request(url, options = {}) {
    const h = selectedSlug && options.method && options.method !== 'GET' && url !== '/api/control/projects' ? await sessions.headers(selectedSlug) : {};
    const response = await fetch(url, {
      ...options,
      headers: { "Content-Type": "application/json", ...h, ...(options.headers || {}) },
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }
    return response.status === 204 ? null : response.json();
  }

  function setTypedFieldOptions(element, fields, selected, placeholder) {
    replaceOptions(
      element,
      segmentLogic.typedFieldOptions(fields, selected, placeholder),
      selected,
    );
  }

  function setSeedFieldOptions(fields, { preserve = true } = {}) {
    const stratify = preserve ? ui.form.elements.stratify_by.value : "";
    const filter = preserve ? byId("filter-attribute").value : "";
    seedFieldTypes = Object.fromEntries(
      (fields || []).map((field) => [field.name, field.type]),
    );
    setTypedFieldOptions(
      ui.form.elements.stratify_by,
      fields,
      stratify,
      "Selecciona un camp",
    );
    setTypedFieldOptions(
      byId("filter-attribute"),
      fields,
      filter,
      "Selecciona un camp",
    );
    updateFilterControls();
  }

  function updateFilterControls({ resetValue = false } = {}) {
    const attribute = byId("filter-attribute").value;
    const type = seedFieldTypes[attribute] || "str";
    const numeric = type.startsWith("int") || type.startsWith("float");
    const boolean = type === "bool";
    const operators = [
      { value: "eq", label: "= · igual a" },
      { value: "ne", label: "≠ · diferent de" },
      ...(numeric ? [
        { value: "gt", label: "> · major que" },
        { value: "gte", label: "≥ · major o igual" },
        { value: "lt", label: "< · menor que" },
        { value: "lte", label: "≤ · menor o igual" },
      ] : []),
    ];
    const operator = byId("filter-operator");
    const selectedOperator = operators.some((entry) => entry.value === operator.value)
      ? operator.value
      : "eq";
    replaceOptions(operator, operators, selectedOperator);
    const input = byId("filter-value");
    const booleanInput = byId("filter-boolean-value");
    input.hidden = boolean;
    booleanInput.hidden = !boolean;
    input.type = numeric ? "number" : "text";
    input.step = type.startsWith("int") ? "1" : "any";
    input.placeholder = numeric ? "Valor numèric" : "Valor exacte";
    if (resetValue) {
      input.value = "";
      booleanInput.value = "";
    }
  }

  function setContextFieldOptions(fields, { preserve = true } = {}) {
    const selected = preserve ? ui.form.elements.context_id_attribute.value : "";
    setTypedFieldOptions(
      byId("context-id-select"),
      fields,
      selected,
      "Sense atribut ID",
    );
  }

  function setLayerOptions(target, layers, preferred = "") {
    const selector = byId(target === "seeds" ? "seed-layer-select" : "context-layer-select");
    const selection = segmentLogic.layerSelection(target, layers, preferred);
    replaceOptions(selector, selection.options, selection.selected);
    return selection.layer;
  }

  function clearLayerOptions(target) {
    const selector = byId(target === "seeds" ? "seed-layer-select" : "context-layer-select");
    replaceOptions(selector, [{ value: "", label: "Selecciona un fitxer SIG" }]);
  }

  function applyInspectedMetadata(target, payload, layerName, { setSource = true } = {}) {
    const layer = setLayerOptions(target, payload.layers, layerName);
    if (!layer) {
      const summary = target === "seeds"
        ? byId("seed-dataset-summary")
        : byId("context-dataset-summary");
      summary.textContent = `${payload.dataset.format} · no conté capes geomètriques`;
      return;
    }
    const fields = (layer.fields || []).map((field) => field.name);
    if (target === "seeds") {
      regionPicker.setLayer(layer);
      if (setSource) {
        fieldValue("source_path", payload.dataset.value);
      }
      fieldValue("source_layer", layer.name);
      if (setSource && layer.crs) fieldValue("source_crs", layer.crs);
      setSeedFieldOptions(layer.fields || []);
      byId("seed-dataset-summary").textContent = `${payload.dataset.format} · ${layer.geometry || "geometria"} · ${fields.length} camps · ${layer.crs || "CRS no declarat"}`;
    } else {
      if (setSource) {
        fieldValue("context_path", payload.dataset.value);
      }
      fieldValue("context_layer", layer.name);
      byId("context-layer-select").value = layer.name;
      setContextFieldOptions(layer.fields || []);
      byId("context-dataset-summary").textContent = `${payload.dataset.format} · ${layer.geometry || "geometria"} · ${fields.length} camps · ${layer.crs || "CRS no declarat"}`;
    }
  }

  function useLocalRaster(payload, edition) {
    const {dataset, raster} = payload;
    const values = {imagery_type: 'geotiff_collection', imagery_folders: dataset.value,
      imagery_crs: raster.crs, resolution_m: raster.resolution_m, imagery_name: dataset.name,
      imagery_product: dataset.name, imagery_provider: edition.provider, imagery_year: edition.year,
      imagery_attribution: edition.attribution, imagery_license: edition.license};
    Object.entries(values).forEach(([key, value]) => fieldValue(key, value));
    inspectionTokens.imagery++;
    inputMetadata.imagery_sources = rasterMetadata(payload);
    regionPicker.setRaster(dataset.value, selectedSlug, edition.attribution);
    updateChipDimensions();
  }

  function useLocalVector(target, payload, layer, role = 'local', parcelId = '') {
    if (target === 'context') {
      if (role === 'extent_local' && !(Number(ui.form.elements.context_buffer_m.value) > 0)) fieldValue('context_buffer_m', 10);
      fieldValue('context_source_type', role);
      fieldValue('context_name', layer.name); fieldValue('context_id_attribute', parcelId);
      fieldValue('context_attribution', payload.pantena?.attribution || '');
      fieldValue('context_license', payload.pantena?.license || '');
      legacyAuxiliary = false; byId('legacy-context-summary').hidden = true;
    }
    inputMetadata[target === 'seeds' ? 'seed_sources' : 'context_sources'] = vectorMetadata(payload, layer);
    inspectionTokens[target]++;
    applyInspectedMetadata(target, payload, layer.name);
  }

  async function inspectConfiguredValue(target, value, layerName) {
    if (!value) return;
    const token = ++inspectionTokens[target];
    const summary = target === 'imagery' ? null : byId(target === 'seeds' ? 'seed-dataset-summary' : 'context-dataset-summary');
    if (summary) summary.textContent = "Carregant capes, geometries i CRS…";
    try {
      const payload = await request("/api/control/spatial/inspect", {
        method: "POST",
        body: JSON.stringify({value, project_slug:selectedSlug, kind:target === 'imagery' ? 'raster' : 'vector'}),
      });
      if (inspectionTokens[target] === token) {
        const role = {seeds:'seed_sources', context:'context_sources', imagery:'imagery_sources'}[target];
        if (target === 'imagery') inputMetadata[role] = {...inputMetadata[role], ...rasterMetadata(payload)};
        else {
          const layer = payload.layers.find(l => l.name === layerName);
          if (!layer) { summary.textContent = 'La capa configurada no és al fitxer.'; return; }
          // A relocated copy may retain saved provenance, but a newly inspected
          // manifest must not inherit another package's scope or download size.
          inputMetadata[role] = {...(payload.pantena ? {} : inputMetadata[role]), ...vectorMetadata(payload, layer)};
          applyInspectedMetadata(target, payload, layerName, {setSource:false});
        }
        updateResourceControl(role);
      }
    } catch (_error) {
      // Existing project-relative or external values may not belong to browser roots.
      if (summary && inspectionTokens[target] === token) {
        summary.textContent = "El dataset no es pot inspeccionar des de les arrels configurades.";
      }
    }
  }

  const projectContainer = () => catalog.projects.find(
    (project) => project.slug === selectedSlug,
  );
  const savedPlan = () => projectContainer()?.calades.find(c => c.calada_id === selectedCalada);
  function selectedProject() {
    const owner = projectContainer(), plan = savedPlan();
    if (projectPage) return owner;
    if (!freshPlan || !owner || (!plan && selectedCalada !== 'inicial')) return plan;
    const base = plan || owner;
    return {...base, execution:null, source:owner.source, input_metadata:owner.input_metadata,
      imagery:{...owner.imagery, context_size_m:base.imagery.context_size_m},
      context_source_type:owner.context_source_type, spatial_context:owner.spatial_context, parcels:owner.parcels, buildings:owner.buildings};
  }
  const projectJobs = () => freshPlan || projectPage ? [] : jobs.filter(job => job.project_slug === selectedSlug && (job.request?.calada_id || 'inicial') === selectedCalada);
  const nextPlanId = () => {
    const plans = projectContainer()?.calades || []; let n = 1;
    while (plans.some(p => p.calada_id === `calada-${n}` || (n === 1 && p.calada_id === 'inicial'))) n++;
    return `calada-${n}`;
  };
  const projectBusy = () => jobs.some(j => j.project_slug === selectedSlug && ['queued','running'].includes(j.state));
  const planRoute = (suffix = '') => `/api/control/projects/${encodeURIComponent(selectedSlug)}${suffix}?calada=${encodeURIComponent(selectedCalada)}`;
  const latestJob = () => projectJobs()[0] || null;
  const activeJob = () => projectJobs().find(
    (job) => ["queued", "running"].includes(job.state),
  ) || null;

  function lines(value) {
    return String(value || "").split("\n").map((item) => item.trim()).filter(Boolean);
  }

  function fieldValue(name, value) {
    const field = ui.form.elements[name];
    if (!field) return;
    if (field.type === "checkbox") field.checked = Boolean(value);
    else {
      const normalized = value ?? "";
      if (
        field.tagName === "SELECT"
        && normalized
        && ![...field.options].some((option) => option.value === String(normalized))
      ) {
        const option = document.createElement("option");
        option.value = String(normalized);
        option.textContent = `${normalized} · configurada`;
        field.append(option);
      }
      field.value = normalized;
    }
  }

  const resourceKindLabels = {
    seed_sources: "Paquet de llavors",
    imagery_sources: "Font d’imatgeria",
    context_sources: "Font d’entorn",
  };
  const resourceFieldDefinitions = {
    seed_sources: {source_path:'Fitxer', source_layer:'Capa de punts', source_crs:'CRS de les llavors'},
    imagery_sources: {imagery_type:'Tipus de font', imagery_name:'Nom', imagery_provider:'Proveïdor',
      imagery_product:'Producte', imagery_year:'Edició', imagery_crs:'CRS', resolution_m:'Resolució (m/px)',
      minimum_coverage:'Cobertura mínima', imagery_folders:'VRT', imagery_attribution:'Atribució', imagery_license:'Llicència'},
    context_sources: {context_source_type:'Ús', context_name:'Nom', context_buffer_m:'Buffer (m)',
      context_spatial_predicate:'Relació espacial', context_path:'Fitxer', context_layer:'Capa',
      context_id_attribute:'Identificador', context_margin_m:'Marge (m)', context_attribution:'Atribució', context_license:'Llicència'},
  };
  const resourceControls = {
    seed_sources: {
      detail: "view-seed-resource", note: "seed-resource-note",
    },
    imagery_sources: {
      detail: "view-imagery-resource", note: "imagery-resource-note",
    },
    context_sources: {
      detail: "view-context-resource", note: "context-resource-note",
    },
  };

  function updateResourceControl(kind) {
    const control = resourceControls[kind];
    const config = resourceConfig(kind);
    const path = kind === 'imagery_sources' ? config.imagery_folders?.[0] : kind === 'seed_sources' ? config.source_path : config.context_path;
    const local = kind === 'context_sources' ? ['local','extent_local'].includes(config.context_source_type) : kind === 'seed_sources' || config.imagery_type === 'geotiff_collection';
    const note = byId(control.note);
    const meta = inputMetadata[kind] || {};
    const raster = kind === 'imagery_sources';
    const caption = raster ? [config.imagery_year, config.resolution_m && `${config.resolution_m} m/px`, config.imagery_crs] : [config.source_layer || config.context_layer, config.source_crs || meta.crs];
    const volume = raster ? [] : vectorSourceSummary(meta,segmentLogic.byteSize,messages.vectorSource,document.documentElement.lang);
    if (raster && meta.file_bytes != null) volume.push(`VRT ${segmentLogic.byteSize(meta.file_bytes)}`);
    if (raster && selectedProject()?.imagery?.area_sources?.length) {
      volume.push(...selectedProject().imagery.area_sources.map(s => `zona: ${s.tiles} de ${s.source_tiles} peces · ${segmentLogic.byteSize(s.tile_bytes)}`));
    } else if (raster && meta.payload_bytes != null) volume.push(`paquet font: ${segmentLogic.byteSize(meta.payload_bytes)}${meta.assets != null ? ` / ${meta.assets.toLocaleString('ca')} peces` : ''} (manifest)`);
    else if (raster && meta.source_file_bytes != null) volume.push(`fitxers font: ${segmentLogic.byteSize(meta.source_file_bytes)}`);
    note.textContent = path && local ? [path.split('/').pop(), ...caption, ...volume].filter(Boolean).join(' · ')
      : kind === 'context_sources' && config.context_source_type === 'disabled' ? 'Sense context addicional'
      : !local ? 'Font anterior: substitueix-la per un fitxer local de Pantena.' : 'Cap fitxer carregat';
    note.title = path || '';
    byId(control.detail).disabled = !(path && local);
    if (kind === 'context_sources') byId('clear-context').hidden = config.context_source_type === 'disabled' && !legacyAuxiliary;
  }

  function clearResourceFields(kind) {
    Object.keys(resourceFieldDefinitions[kind]).forEach(name => fieldValue(name, ""));
  }

  function setConditionalFields() {
    sample.fields();
    updateExecutionPlanSummary();
  }

  function updateExecutionPlanSummary() {
    runControls.describe(modelsPanel.selected());
  }

  function renderExecutionEstimate(estimate) {
    if (!estimate) {
      ui.executionEstimate.hidden = true;
      ui.executionEstimate.replaceChildren();
      return;
    }
    const presentation = segmentLogic.executionEstimatePresentation(estimate);
    const estimateCard = (part, iconName) => {
      const card = document.createElement("article");
      card.className = `estimate-card ${part.tone}`;
      const heading = document.createElement("h4");
      heading.className = "heading-with-icon";
      const headingText = document.createElement("span");
      headingText.textContent = part.title;
      heading.append(iconElement(iconName), headingText);
      const value = document.createElement("strong");
      value.textContent = part.value;
      const detail = document.createElement("p");
      detail.textContent = part.detail;
      card.append(heading, value, detail);
      return card;
    };
    const heading = document.createElement("div");
    heading.className = "estimate-heading";
    const title = document.createElement("b");
    title.textContent = "Estimació abans d’executar";
    const note = document.createElement("span");
    note.textContent = "La projecció històrica i el pressupost de pauses remotes tenen bases diferents.";
    heading.append(title, note);
    const cards = [estimateCard(presentation.history, "analysis")];
    if (presentation.remotePacing) {
      cards.push(estimateCard(presentation.remotePacing, "context"));
    }
    const grid = document.createElement("div");
    grid.className = "estimate-grid";
    grid.append(...cards);
    ui.executionEstimate.replaceChildren(heading, grid);
    ui.executionEstimate.hidden = false;
  }

  function fieldValueOr(name, fallback) {
    return ui.form.elements[name]?.value || fallback;
  }

  function isExtentContext(sourceType) {
    return segmentLogic.isExtentContext(sourceType);
  }

  function populateProject(project) {
    resetPreflight();
    loadedHash = project.configuration_sha256;
    preloadedDraft = false;
    inputMetadata = {...(project.input_metadata || {})};
    editorMode = "edit";
    ui.duplicate.hidden = false;
    dirty = false;
    seedFieldTypes = {};
    inspectionTokens.seeds += 1;
    inspectionTokens.context += 1;
    inspectionTokens.imagery += 1;
    clearLayerOptions("seeds");
    setSeedFieldOptions([], { preserve: false });
    clearLayerOptions("context");
    setContextFieldOptions([], { preserve: false });
    ui.form.reset();
    resetCrew();
    fieldValue('draft_plan_name', `Eixida ${nextPlanId().split('-')[1]}`);
    fieldValue("slug", project.slug);
    ui.form.elements.slug.disabled = true;
    const owner = projectContainer() || project;
    sessions.enter(owner.slug).catch(error=>{ui.message.textContent=error.message;});
    fieldValue("name", owner.name);
    fieldValue('raster_retention',owner.raster_retention || 'crops');
    fieldValue("description", owner.description);
    fieldValue("source_path", project.source.path);
    fieldValue("source_layer", project.source.layer);
    fieldValue("source_crs", project.source.crs);

    const selection = project.selection || {};
    regionPicker.set(selection.region, project.source.crs);
    const mode = selection.source_fids?.length ? "fids" : selection.count == null ? "all" : "count";
    fieldValue("selection_mode", mode);
    fieldValue("count", selection.count ?? 50);
    fieldValue("source_fids", (selection.source_fids || []).join(", "));
    fieldValue("selection_strategy", selection.strategy || "source_order");
    fieldValue("random_seed", selection.random_seed ?? 0);
    fieldValue("stratify_by", selection.stratify_by || "");
    fieldValue("source_filters", Object.keys(selection.filters || {}).length ? JSON.stringify(selection.filters) : "");

    fieldValue("imagery_type", project.imagery.source_type || "wms");
    fieldValue("imagery_name", project.imagery.source);
    fieldValue("imagery_crs", project.imagery.crs);
    fieldValue("imagery_provider", project.imagery.provider);
    fieldValue("imagery_product", project.imagery.product);
    fieldValue("imagery_year", project.imagery.year);
    fieldValue("imagery_attribution", project.imagery.attribution || "");
    fieldValue("imagery_license", project.imagery.license || "");
    fieldValue("resolution_m", project.imagery.resolution_m);
    fieldValue("context_size_m", project.imagery.context_size_m);
    fieldValue("minimum_coverage", project.imagery.minimum_coverage);
    fieldValue("imagery_folders", (project.imagery.folders || []).join("\n"));
    const [previewRaster, ...otherRasters] = project.imagery.folders || [];
    regionPicker.setRaster(!otherRasters.length && /\.(vrt|tiff?)$/i.test(previewRaster || '') ? previewRaster : null,
      project.slug, project.imagery.attribution);

    const spatialContext = project.spatial_context || {};
    const contextSource = spatialContext.source || {};
    const rawContextSource = project.context_source_type || (
      spatialContext.enabled ? contextSource.type || "local" : "disabled"
    );
    const selectedContextSource = rawContextSource === "extent_local"
      ? "extent_local"
      : isExtentContext(rawContextSource) ? "extent_wfs" : rawContextSource;
    fieldValue(
      "context_name",
      isExtentContext(selectedContextSource)
        ? project.parcels?.name || ""
        : spatialContext.name || "",
    );
    fieldValue(
      "context_buffer_m",
      isExtentContext(selectedContextSource)
        ? project.parcels?.query_buffer_m ?? 10
        : spatialContext.buffer_m ?? 0,
    );
    fieldValue("context_source_type", selectedContextSource);
    fieldValue(
      "context_path",
      selectedContextSource === "extent_local"
        ? project.parcels?.path
        : contextSource.path,
    );
    fieldValue(
      "context_service_url",
      isExtentContext(selectedContextSource)
        ? project.parcels?.service_url
        : contextSource.service_url,
    );
    fieldValue(
      "context_layer",
      isExtentContext(selectedContextSource)
        ? project.parcels?.type_name || project.parcels?.layer
        : contextSource.layer,
    );
    const configuredContextLayer = selectedContextSource === "extent_local"
      ? project.parcels?.layer
      : contextSource.layer;
    if (["local", "extent_local"].includes(selectedContextSource) && configuredContextLayer) {
      const option = document.createElement("option");
      option.value = configuredContextLayer;
      option.textContent = `${configuredContextLayer} · configurada`;
      byId("context-layer-select").append(option);
      byId("context-layer-select").value = configuredContextLayer;
    }
    const configuredContextId = selectedContextSource === "extent_local"
      ? project.parcels?.id_attribute
      : contextSource.id_attribute;
    fieldValue("context_id_attribute", configuredContextId);
    if (["local", "extent_local"].includes(selectedContextSource) && configuredContextId) {
      setTypedFieldOptions(
        byId("context-id-select"),
        [],
        configuredContextId,
        "Sense atribut ID",
      );
    }
    fieldValue("context_filter", contextSource.filter);
    fieldValue(
      "context_spatial_predicate",
      isExtentContext(selectedContextSource)
        ? project.parcels?.spatial_predicate || "intersects"
        : spatialContext.spatial_predicate || "intersects",
    );
    fieldValue("context_margin_m", project.parcels?.context_margin_m ?? 16);
    fieldValue(
      "context_attribution",
      isExtentContext(selectedContextSource)
        ? project.parcels?.attribution
        : contextSource.attribution,
    );
    fieldValue(
      "context_license",
      isExtentContext(selectedContextSource)
        ? project.parcels?.license
        : contextSource.license,
    );
    fieldValue("max_context_width_px", project.context_limits?.max_context_width_px ?? project.parcels?.max_context_width_px ?? 4096);
    fieldValue("max_context_height_px", project.context_limits?.max_context_height_px ?? project.parcels?.max_context_height_px ?? 4096);
    legacyAuxiliary = Boolean(project.buildings?.enabled || (project.parcels?.enabled && !isExtentContext(selectedContextSource)));
    byId('legacy-context-summary').hidden = !legacyAuxiliary;
    fieldValue("vocabulary_positive_labels", (project.vocabulary?.positive_labels || []).join("\n"));
    fieldValue("vocabulary_negative_labels", (project.vocabulary?.negative_labels || []).join("\n"));
    document.querySelectorAll("[data-evidence-model]").forEach((input) => {
      input.checked = (project.model_roles?.evidence || []).includes(input.dataset.evidenceModel);
    });
    document.querySelectorAll("[data-proposal-model]").forEach((input) => {
      input.checked = (project.model_roles?.proposal || []).includes(input.dataset.proposalModel);
    });
    setParameterValues(project);
    refreshPeople();
    runControls.load(project.run);
    byId("seed-dataset-summary").textContent = "Explora un fitxer per descobrir capes i camps.";
    byId("context-dataset-summary").textContent = "La font es consulta dins del context de cada mostra més el buffer.";
    ui.message.textContent = "";
    setConditionalFields();
    updateChipDimensions();
    updateEditorState();
    inspectConfiguredValue("seeds", project.source.path, project.source.layer);
    if (projectPage && project.imagery.source_type === 'geotiff_collection' && project.imagery.folders?.length === 1 && inputMetadata.imagery_sources?.file_bytes == null) {
      inspectConfiguredValue('imagery', project.imagery.folders[0]);
    }
    if (["local", "extent_local"].includes(selectedContextSource)) {
      inspectConfiguredValue(
        "context",
        selectedContextSource === "extent_local" ? project.parcels?.path : contextSource.path,
        configuredContextLayer,
      );
    }
  }

  function startNewProject() {
    if (projectPage) sessions.enter(null).catch(() => {});
    resetPreflight();
    preloadedDraft = false;
    starterSlug = '';
    returnToDraft = false; loadedHash = null;
    inputMetadata = {}; legacyAuxiliary = false;
    selectedSlug = null;
    selectedCalada = 'inicial';
    rememberProjectLocation();
    editorMode = "create";
    ui.duplicate.hidden = true;
    dirty = false;
    seedFieldTypes = {};
    inspectionTokens.seeds += 1;
    inspectionTokens.context += 1;
    inspectionTokens.imagery += 1;
    clearLayerOptions("seeds");
    setSeedFieldOptions([], { preserve: false });
    clearLayerOptions("context");
    setContextFieldOptions([], { preserve: false });
    ui.form.reset();
    resetCrew();
    for (const [input, initial] of initialHiddenFields) input.value = initial;
    regionPicker.setRaster(null);
    regionPicker.set(null, '');
    refreshPeople();
    ui.form.elements.slug.disabled = false;
    setParameterValues(null);
    document.querySelectorAll("[data-proposal-model], [data-evidence-model]").forEach((input) => {
      input.checked = false;
    });
    byId("seed-dataset-summary").textContent = "Explora un fitxer per descobrir capes i camps.";
    byId("context-dataset-summary").textContent = "La font es consulta dins del context de cada mostra més el buffer.";
    byId("legacy-context-summary").hidden = true;
    ui.message.textContent = 'Tria les fonts i desa la campanya per passar a Eixides.';
    setConditionalFields();
    updateChipDimensions();
    renderProjects();
    updateEditorState();
  }

  async function suggestOpeningDraft() {
    // A slow USB inspection must not replace a project or a draft being edited.
    const revision = validationRevision;
    const untouched = () => revision === validationRevision && editorMode === 'create' && !dirty && !document.querySelector('dialog[open], .guide-drawer:popover-open');
    try {
      const preset = await request('/api/control/startup-draft');
      if (!untouched()) return;
      if (!preset) {
        ui.message.textContent = 'Tria les fonts de la campanya o connecta el disc de dades i torna a obrir aquesta vista.';
        return;
      }
      let slug = preset.slug;
      for (let i = 2; catalog.projects.some(p => p.slug === slug); i++) {
        const suffix = `-${i}`;
        slug = preset.slug.slice(0, 63 - suffix.length).replace(/-+$/, '') + suffix;
      }
      fieldValue('name', preset.name); fieldValue('slug', slug); fieldValue('description', preset.description || '');
      useLocalVector('seeds', preset.seeds, preset.seeds.layers.find(l => l.name === preset.seeds.layer));
      useLocalRaster(preset.imagery, preset.edition);
      if (preset.context) useLocalVector('context', preset.context, preset.context.layers.find(l => l.name === preset.context.layer));
      fieldValue('selection_mode', preset.count == null ? 'all' : 'count');
      fieldValue('selection_strategy', 'source_order'); if (preset.count != null) fieldValue('count', preset.count);
      fieldValue('prepare_only', preset.prepare_only);
      fieldValue('vocabulary_positive_labels', (preset.vocabulary?.positive_labels || []).join('\n'));
      fieldValue('vocabulary_negative_labels', (preset.vocabulary?.negative_labels || []).join('\n'));
      for (const input of ui.form.querySelectorAll('[data-proposal-model]')) input.checked = input.dataset.proposalModel === preset.proposal_model;
      preloadedDraft = true;
      starterSlug = preset.slug;
      ui.message.textContent = preset.fallback ? 'El primer conjunt no està disponible. Revisa les dades de reserva abans de validar.'
        : 'Revisa les fonts i desa la campanya per preparar la primera eixida.';
      setConditionalFields(); updateEditorState();
    } catch (error) {
      if (untouched()) {
        startNewProject();
        ui.message.textContent = 'No s’han pogut precarregar les dades. Tria els fitxers amb els botons de càrrega.';
      }
    }
  }

  function visibleControl(control) {
    return !control.closest("[hidden]");
  }

  // Only an explicit correction (or the invalid field the user submitted)
  // opens its editor. Background checks must never take focus from the form.
  function correctionControl(name) {
    if (!projectPage && ['seed_layer','imagery','geometric_context'].includes(name)) return byId('project-view-link');
    const selectors = { seed_layer: '#browse-seeds', selection: '#selection-mode',
      imagery: '#browse-imagery', geometric_context: '#browse-context',
      crops: '[name=context_size_m]', models: '[data-proposal-model]',
      vocabulary: '[name=vocabulary_positive_labels]', device: ui.form.elements.device.hidden ? (byId('use-cpu').hidden ? '#device-summary' : '#use-cpu') : '[name=device]' };
    return selectors[name] ? ui.form.querySelector(selectors[name]) : null;
  }

  function revealControl(control) {
    // Legacy metadata inputs remain in the payload but are edited via the
    // corresponding resource chooser, not by focusing CSS-hidden inputs.
    if (control.closest('.resource-backed-fields')) {
      control = control.closest('.form-section').querySelector('.load-input');
    }
    const dialogs = [];
    for (let d = control.closest('dialog'); d; d = d.parentElement?.closest('dialog')) dialogs.unshift(d);
    for (const dialog of dialogs) if (!dialog.open) dialog.showModal();
    control.focus();
    control.scrollIntoView({block: 'nearest'});
  }

  function markInvalidControl(control, message) {
    if (!control || !visibleControl(control)) return;
    control.setAttribute("aria-invalid", "true");
    const container = control.closest(".field, .check-field, .model-config-card");
    if (!container) return;
    container.classList.add("validation-error");
    container.dataset.validationError = message;
  }

  function clearControlValidation(control) {
    if (!control) return;
    control.removeAttribute("aria-invalid");
    const container = control.closest(".field, .check-field, .model-config-card");
    if (container && !container.querySelector('[aria-invalid="true"]')) {
      container.classList.remove("validation-error");
      delete container.dataset.validationError;
    }
  }

  function clearValidationMarks() {
    ui.form.querySelectorAll('[aria-invalid="true"]').forEach((control) => {
      control.removeAttribute("aria-invalid");
    });
    ui.form.querySelectorAll(".validation-error").forEach((container) => {
      container.classList.remove("validation-error");
      delete container.dataset.validationError;
    });
  }

  function markClientValidationErrors() {
    clearValidationMarks();
    [...ui.form.elements].forEach((control) => {
      if (control.willValidate && !control.validity.valid) {
        markInvalidControl(control, control.validationMessage);
      }
    });
  }

  function markPreflightErrors(checks) {
    clearValidationMarks();
    checks.filter((check) => check.status === "error").forEach((check) => {
      const target = correctionControl(check.name);
      markInvalidControl(target, check.message);
      for (let d = target?.closest('dialog'); d; d = d.parentElement?.closest('dialog')) {
        markInvalidControl(ui.form.querySelector(`[aria-controls="${d.id}"]`), check.message);
      }
    });
  }

  function projectPayload() {
    markClientValidationErrors();
    const invalid = [...ui.form.elements].find(control => control.willValidate && !control.validity.valid && visibleControl(control));
    if (invalid) {
      revealControl(invalid);
      invalid.reportValidity();
      throw new Error('Revisa el camp marcat abans de continuar.');
    }
    const payload = {...resourceConfig('seed_sources'), ...resourceConfig('imagery_sources'), ...resourceConfig('context_sources'),
      slug:selectedSlug || ui.form.elements.slug.value, name:ui.form.elements.name.value, description:ui.form.elements.description.value,
      starter:starterSlug, raster_retention:ui.form.elements.raster_retention.value,
       input_metadata:inputMetadata, building_source:'disabled'};
    for (const [valid, message, id] of [
      [/\.(gpkg|geojson)$/i.test(payload.source_path) && payload.source_layer, 'Carrega les llavors de Pantena i tria la capa de punts.', 'browse-seeds'],
      [payload.imagery_type === 'geotiff_collection' && payload.imagery_folders?.length && payload.imagery_folders.every(v => /\.vrt$/i.test(v)), 'Carrega el mosaic VRT local de Pantena.', 'browse-imagery'],
      [!legacyAuxiliary && ['disabled','local','extent_local'].includes(payload.context_source_type), 'Substitueix o lleva la font de context anterior.', 'browse-context'],
    ]) if (!valid) { byId(id).focus(); throw new Error(message); }
    payload.context_enabled = payload.context_source_type === 'local';
    if (!selectedSlug && crewToggle.checked) payload.members = crew.value();
    if (projectContainer()) payload.base_sha256 = loadedHash;
    return payload;
  }

  function inferencePayload() {
    const payload = sample.payload();
    for (const key of ['context_size_m','max_context_width_px','max_context_height_px']) payload[key] = ui.form.elements[key].value;
    payload.proposal_models = [...ui.form.querySelectorAll('[data-proposal-model]:checked')].map(i=>i.dataset.proposalModel);
    Object.assign(payload, runControls.payload());
    if (!payload.proposal_models.length) {
      document.querySelectorAll("[data-proposal-model]").forEach((input) => {
        markInvalidControl(input, "Selecciona almenys un model de proposta");
      });
      const proposal = correctionControl('models');
      if (proposal) revealControl(proposal);
      throw new Error("Selecciona almenys un model de proposta.");
    }
    payload.models = [
      ...payload.proposal_models,
      ...[...document.querySelectorAll("[data-evidence-model]:checked")]
        .map((input) => input.dataset.evidenceModel),
    ];
    payload.vocabulary = {
      positive_labels: lines(ui.form.elements.vocabulary_positive_labels.value),
      negative_labels: lines(ui.form.elements.vocabulary_negative_labels.value),
    };
    payload.model_settings = segmentLogic.stripModelVocabulary(
      editorMode === "edit" ? selectedProject()?.model_settings : {},
    );
    document.querySelectorAll("[data-model-parameter]").forEach((input) => {
      const model = input.dataset.modelParameter;
      const parameter = input.dataset.parameterName;
      payload.model_settings[model] ||= {};
      if (input.dataset.parameterType === "boolean") {
        payload.model_settings[model][parameter] = input.checked;
      } else {
        const value = Number(input.value);
        if (input.value === "" || !Number.isFinite(value)) {
          markInvalidControl(input, `El paràmetre ${parameter} requereix un número`);
          throw new Error(`El paràmetre ${parameter} de ${model} requereix un número.`);
        }
        payload.model_settings[model][parameter] = value;
      }
    });
    return payload;
  }

  function resourceConfig(kind) {
    return Object.fromEntries(Object.keys(resourceFieldDefinitions[kind]).flatMap(name => {
      const field = ui.form.elements[name];
      if (!field) return [];
      if (name === "imagery_folders") {
        const value = lines(field.value);
        return value.length ? [[name, value]] : [];
      }
      const value = String(field.value || "").trim();
      if (!value) return [];
      return [[name, field.type === 'number' ? Number(value) : value]];
    }));
  }

  function resourceLabel(kind) {
    if (kind === "seed_sources") {
      return fieldValueOr("source_layer", "Font de llavors");
    }
    if (kind === "imagery_sources") {
      return fieldValueOr("imagery_name", "Ortofoto");
    }
    return fieldValueOr("context_name", "Entorn espacial");
  }

  function showResourceDetails(kind) {
    const config = resourceConfig(kind), metadata = inputMetadata[kind] || {};
    byId("resource-detail-kind").textContent = resourceKindLabels[kind];
    byId("resource-detail-title").textContent = resourceLabel(kind);
    byId("resource-detail-description").textContent = metadata.manifest ? 'Metadades de Pantena i de la capçalera del fitxer.' : 'Metadades locals desades a la campanya.';
    const labels = {...resourceFieldDefinitions[kind]};
    Object.assign(labels,{id:'Paquet de Pantena', manifest:'Manifest', provider:'Proveïdor', year:'Any', layer:'Capa',
      width:'Amplada (px)',height:'Alçada (px)',bands:'Bandes',dependencies:'Fitxers (VRT inclòs)',feature_count:'Geometries',
      attribution:'Atribució',license:'Llicència',assembled_at:'Preparat el',product:'Producte',geometry:'Geometria',municipality:'Municipi',seed_source:'Font de llavors',
      province_codes:messages.vectorSource.provinces, parcels:messages.vectorSource.parcels,
      file_bytes:messages.vectorSource.file, manifest_bytes:'Fitxer del manifest', payload_bytes:messages.vectorSource.downloads, assets:'Fitxers de la descàrrega original',source_file_bytes:'Fitxers font del VRT'});
    ui.resourceDetailData.replaceChildren(...Object.entries({...config, ...metadata}).filter(([,v]) => v != null).map(([name, value]) => {
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = labels[name] || name.replaceAll("_", " ");
      detail.textContent = name.endsWith('_bytes') ? `${segmentLogic.byteSize(value)} (${Number(value).toLocaleString('ca')} B)`
        : Array.isArray(value) ? value.join("\n") : String(value);
      row.append(term, detail);
      return row;
    }));
    ui.resourceDetailDialog.showModal();
  }

  function executionLabel(project) {
    const active = jobs.find(job => job.project_slug === project.slug && (job.request?.calada_id || 'inicial') === project.calada_id && ['queued','running'].includes(job.state));
    if (active) return active.state === "running" ? "Executant" : "En cua";
    if (project.execution?.prepare_only) return 'Només preparació';
    if (project.execution?.state === 'completed' && !project.execution.reviewable) return 'Sense resultat revisable';
    const state = project.execution?.state;
    return {
      reviewable: "Resultat disponible per revisar",
      prepared: "Preparat",
      stale: "Canvis pendents",
      invalid: "Resultat invàlid",
      incomplete: "Incomplet",
      completed: "Complet",
    }[state] || "Sense executar";
  }

  function renderProjects() {
    const title = editorMode === 'create' || selectedProject()
      ? ui.form.elements.name.value.trim() || (editorMode === 'create' ? 'Campanya nova' : selectedProject().name || selectedSlug)
      : '';
    const unsaved = projectPage && (dirty || editorMode === 'create');
    const target = byId('status-project-name');
    const label = title && `${title}${unsaved ? ' *' : ''}`;
    if (target.textContent !== label) {
      target.textContent = label;
      target.title = target.ariaLabel = title ? `${title} · ${unsaved ? 'pendent de desar' : 'desat'}` : '';
    }
    byId('status-calada-name').textContent = projectPage ? '' : `${freshPlan ? ui.form.elements.draft_plan_name.value || 'Nova eixida' : savedPlan()?.calada_name || ''}${freshPlan || dirty ? ' *' : ''}`;
    document.title = ['Salabret', label, byId('status-calada-name').textContent].filter(Boolean).join(' · ');
  }
  const openLibrary = projectLibrary(byId('project-picker'), messages.library,
    p => selectProject(p.slug,p.calades[0]?.calada_id || 'inicial',true), executionLabel);
  byId('open-projects').onclick = () => openLibrary(catalog,selectedSlug);

  function updateToolNavigation(project) {
    const navPlan = savedPlan();
    const activeDraft = freshPlan || returnToDraft;
    const canCheck = navPlan?.execution?.reviewable && !activeDraft && !activeJob() && !dirty;
    const reason = navPlan?.execution?.prepare_only ? 'Cal fer una eixida amb inferència; aquesta només ha preparat imatges.'
      : 'Cal acabar la inferència d’aquesta eixida abans de passar a Revisió.';
    const params = new URLSearchParams(); if (projectContainer()) {
      params.set('project',selectedSlug); if (navPlan) params.set('calada',selectedCalada);
      if (activeDraft) params.set('draft','1');
    }
    window.SalabretFlow.set(canCheck ? params.toString() : '', reason, {
      projectSlug: params.get('project') || '',
      projectUrl:'/projects' + (params.size ? '?' + params : ''),
      planUrl:projectContainer() && !(projectPage && dirty) ? '/segment?' + params : null,
    });
  }

  function updateEditorState() {
    const project = selectedProject();
    const owner = projectContainer();
    renderProjects();
    const select = byId('calada-select');
    const plans = owner?.calades || [];
    const runOptions = plans.map(p => ({value:p.calada_id, label:p.calada_name}));
    if (freshPlan) runOptions.push({value:'@draft', label:'Esborrany de pla'});
    const shown = freshPlan ? '@draft' : selectedCalada;
    const key = JSON.stringify([runOptions,shown]);
    if (select.dataset.options !== key) {
      replaceOptions(select, runOptions, shown);
      select.dataset.options = key;
    }
    const savingPlan = ui.save.getAttribute('aria-busy') === 'true';
    select.disabled = runOptions.length < 2 || savingPlan;
    byId('new-calada').disabled = !project || freshPlan || projectBusy() || dirty || savingPlan;
    byId('draft-plan-name-field').hidden = !freshPlan;
    byId('new-calada').title = dirty || !project ? 'Desa la configuració abans de crear una altra eixida.' : 'Una execució nova dins de la campanya oberta';
    const editing = Boolean(project) || editorMode === 'create';
    ui.empty.hidden = editing;
    ui.editor.hidden = !editing;
    byId('project-state').hidden = !editing;
    ui.danger.hidden = !projectPage || !owner;
    if (!editing) { ui.actions.hidden = true; updateToolNavigation(null); return; }
    const active = activeJob();
    const readOnly = projectPage ? Boolean(owner?.data_locked) : !freshPlan && segmentLogic.isReadOnlyExecution(project?.execution);
    ui.editor.classList.toggle("read-only", readOnly);
    ui.form.setAttribute("aria-readonly", String(readOnly));
    byId('new-crew').hidden = !projectPage || editorMode !== 'create';
    ui.actions.hidden = projectPage;
    ui.actions.classList.toggle('locked', readOnly || Boolean(active));
    ui.form.querySelectorAll("input, select, textarea, button").forEach((control) => {
      if (control.closest('#execution-panel') || control.id === "request-delete" || control.hasAttribute('data-view-control')) return;
      control.disabled = !!control.closest('[data-screen][hidden], #new-crew[hidden], #new-crew-roles[hidden]') || Boolean(active) || readOnly;
    });
    Object.keys(resourceControls).forEach(updateResourceControl);
    runControls.refresh(readOnly, catalog.devices?.cuda_available);
    byId('imagery-binding-note').textContent = project?.imagery?.area_sources?.length ? 'Còpia de zona: només hi ha cobertura a les peces incloses. Per buscar fora de la zona cal obrir la campanya amb el mosaic original.'
      : readOnly ? 'Fonts compartides amb els plans desats.' : 'Tria les fonts que compartiran tots els plans. Pots modificar-les fins que deses el primer pla.';
    if (editorMode === "edit") ui.form.elements.slug.disabled = true;
    if (!projectPage) {
      ui.form.elements.name.disabled = ui.form.elements.description.disabled = true;
    }
    const checking = ui.validate.getAttribute('aria-busy') === 'true';
    const saving = ui.save.getAttribute('aria-busy') === 'true';
    for (const id of ['new-project','import-project','open-projects','duplicate-project','request-delete']) byId(id).disabled = saving;
    byId('request-delete').disabled = !projectPage || !owner || saving || projectBusy() || Boolean(owner.data_locked);
    byId('request-delete').title = byId('request-delete').disabled ? 'No es pot eliminar una campanya amb eixides, resultats o en execució.' : 'Elimina la campanya';
    ui.validate.disabled = projectPage || readOnly || Boolean(active) || checking || saving;
    ui.save.disabled = readOnly || projectBusy() || checking || saving || (!dirty && !preloadedDraft && !freshPlan);
    if (projectPage) {
      showReviewPlan(owner, selectedCalada);
      ui.duplicate.hidden = !owner;
      byId('package-project').hidden = !owner;
      byId('package-project').disabled = saving || projectBusy();
      const saved = Boolean(owner) && !dirty && !saving;
      const saveLabel = saving ? 'Desant…' : saved ? 'Campanya desada' : 'Desa campanya';
      ui.save.querySelector('span').textContent = ui.save.title = saveLabel;
      ui.save.querySelector('use').setAttribute('href', `/static/workbench.svg#${saved ? 'validate' : 'save'}`);
      byId('project-lock-note').textContent = readOnly ? 'Les dades estan bloquejades perquè ja hi ha calades. Tria «Clona sense calades…» per modificar-les.'
        : owner ? 'Pots modificar les dades fins que deses el primer pla d’eixida.' : 'Desa la identitat i les fonts abans de preparar una eixida.';
      byId('project-state').hidden = !readOnly;
      byId('project-state').textContent = readOnly ? 'Campanya amb eixides · només lectura' : '';
      updateToolNavigation(owner); return;
    }
    ui.execute.disabled = projectBusy()
      || checking || saving || ui.execute.getAttribute('aria-busy') === 'true'
       || readOnly || freshPlan
      || dirty
      || !preflightReady
       || editorMode === "create";
    byId('execute-hint').textContent = readOnly ? 'Eixida tancada.' : active ? 'Execució en curs.' : !ui.execute.disabled ? 'Configuració validada i desada.'
      : draftValidated ? 'Desa el pla per habilitar «Executa».' : 'Desa el pla i comprova’l abans d’executar.';
    const stateLabel = active ? executionLabel(project) : readOnly ? 'Eixida executada · només lectura'
      : checking ? 'Comprovant…' : saving ? 'Desant…' : ui.actions.dataset.validation === 'blocked' ? 'Cal corregir el pla'
      : draftValidated ? 'Esborrany comprovat' : freshPlan ? 'Pla sense desar' : dirty ? 'Canvis sense desar' : preflightReady ? 'A punt per executar' : 'Pla desat';
    if (byId('project-state').textContent !== stateLabel) byId('project-state').textContent = stateLabel;
    byId("project-state").classList.toggle("unsaved", dirty);
    if (readOnly) {
      const failed = Object.entries(project.execution.model_results || {}).filter(([,v]) => v.status === 'failed');
      const failures = failed.map(([id]) => catalog.models.find(m => m.name === id)?.label || id);
      ui.message.textContent = failures.length ? `No s’ha completat la inferència de ${failures.join(', ')}. Consulta Execució i tria «Nova eixida» per tornar-ho a provar.`
        : project.execution.prepare_only ? 'S’han preparat les imatges; no s’havia demanat inferència.'
        : project.execution.counts?.review_masks === 0 ? 'Els models han acabat sense proposar màscares amb aquests paràmetres.'
        : 'Eixida finalitzada. Pots consultar-la o crear-ne una de nova dins de la campanya.';
    } else if (active) ui.message.textContent = 'Eixida en curs. Els paràmetres estan bloquejats.';
    else if (projectBusy()) ui.message.textContent = 'Hi ha una altra eixida en curs dins de la campanya. Espera que acabe per executar aquesta.';
    else if (!dirty && !preflightReady && latestJob()?.state === 'failed' && !ui.actions.dataset.validation) {
      ui.message.textContent = 'L’eixida ha fallat. Consulta el registre a Execució i valida abans de tornar-ho a provar.';
    }
    const evidence = [...ui.form.querySelectorAll('[data-evidence-model]')];
    byId('zero-shot-model-summary').textContent = `${evidence.length} disponibles · ${evidence.filter(input => input.checked).length} seleccionats`;
    updateToolNavigation(project);
    ui.form.dispatchEvent(new Event('calada-refreshed'));
    regionPicker.sync();
    renderExecution();
  }

  async function selectProject(slug, calada = 'inicial', reopen = false) {
    if (dirty && !window.confirm("Descartar els canvis no desats?")) {
      return false;
    }
    forgetDraft(); selectedSlug = slug; selectedCalada = calada; freshPlan = returnToDraft = false;
    const project = selectedProject();
    if (!project) return false;
    if (reopen) await sessions.enter(slug,{fresh:true});
    populateProject(project);
    renderProjects();
    rememberProjectLocation();
    return true;
  }

  function rememberProjectLocation() {
    const url = new URL(location.href);
    url.searchParams.delete('action');
    url.searchParams.delete('blocked'); url.searchParams.delete('workspace');
    if (selectedSlug) url.searchParams.set('project', selectedSlug);
    else url.searchParams.delete('project');
    if (selectedSlug) url.searchParams.set('calada', selectedCalada); else url.searchParams.delete('calada');
    if (freshPlan || returnToDraft) url.searchParams.set('draft','1'); else url.searchParams.delete('draft');
    history.replaceState(null, '', url);
  }

  // Tab-local unsaved form, never a saved plan or a reusable preflight grant.
  const draftKey = () => `salabret:draft:2:${projectPage ? 'project' : 'plan'}:${selectedSlug || ''}:${projectPage ? '' : selectedCalada}:${freshPlan ? 'new' : ''}`;
  function forgetDraft() { try { sessionStorage.removeItem(draftKey()); } catch {} }
  function rememberDraft() {
    const values = {}, models = {};
    for (const el of ui.form.elements) {
      if (el.name) values[el.name] = el.type === 'checkbox' ? el.checked : el.value;
      const key = el.dataset.proposalModel || el.dataset.evidenceModel || (el.dataset.modelParameter && `${el.dataset.modelParameter}:${el.dataset.parameterName}`);
      if (key) models[key] = el.type === 'checkbox' ? el.checked : el.value;
    }
    try { sessionStorage.setItem(draftKey(), JSON.stringify({values, models, inputMetadata, legacyAuxiliary, starterSlug,
      members:crewToggle.checked ? crew.draft() : null, hash:loadedHash})); } catch {}
  }
  function restoreDraft() {
    let d;
    try { d = JSON.parse(sessionStorage.getItem(draftKey())); } catch { return false; }
    if (!d || d.hash !== (selectedProject()?.configuration_sha256 || null) || projectBusy() || (projectPage ? projectContainer()?.data_locked : segmentLogic.isReadOnlyExecution(selectedProject()?.execution))) return false;
    resetPreflight();
    for (const target of Object.keys(inspectionTokens)) inspectionTokens[target]++;
    Object.entries(d.values).forEach(([key,value]) => fieldValue(key,value));
    if (!selectedSlug) resetCrew(d.members);
    if (d.values.region_enabled && !Object.hasOwn(d.values,'region_extent')) {
      fieldValue('region_extent',formatExtent({crs:d.values.region_crs, bbox:['west','south','east','north'].map(k => d.values[`region_${k}`] ?? '')}));
    }
    for (const el of ui.form.elements) {
      const key = el.dataset.proposalModel || el.dataset.evidenceModel || `${el.dataset.modelParameter}:${el.dataset.parameterName}`;
      if (Object.hasOwn(d.models,key)) { if (el.type === 'checkbox') el.checked = d.models[key]; else el.value = d.models[key]; }
    }
    inputMetadata = d.inputMetadata; legacyAuxiliary = d.legacyAuxiliary; starterSlug = d.starterSlug || '';
    dirty = true; setConditionalFields(); updateChipDimensions(); updateEditorState();
    inspectConfiguredValue('seeds', d.values.source_path, d.values.source_layer);
    if (['local','extent_local'].includes(d.values.context_source_type)) inspectConfiguredValue('context', d.values.context_path, d.values.context_layer);
    ui.message.textContent = 'Esborrany recuperat en aquesta finestra.';
    return true;
  }

  byId('calada-select').onchange = async e => { if (!await selectProject(selectedSlug, e.target.value)) e.target.value = freshPlan ? '@draft' : selectedCalada; };
  byId('use-cpu').onclick = () => { fieldValue('device','cpu'); markDirty(); };
  byId('new-calada').onclick = () => {
    byId('new-calada-form').elements.name.value = `Eixida ${nextPlanId().split('-')[1]}`;
    byId('new-calada-source').textContent = `${projectContainer().name} · A partir de: ${selectedProject().calada_name}`;
    byId('new-calada-error').textContent = ''; byId('new-calada-dialog').showModal();
  };
  byId('cancel-new-calada').onclick = () => byId('new-calada-dialog').close();
  byId('new-calada-form').onsubmit = e => {
    e.preventDefault(); const name = e.target.elements.name.value.trim(); if (!name) return;
    freshPlan = true; populateProject(selectedProject()); fieldValue('draft_plan_name',name);
    rememberProjectLocation(); markDirty(); byId('new-calada-dialog').close();
    ui.message.textContent = 'Pla en esborrany. «Desa pla» el registrarà dins de la campanya.';
  };
  const vocabularyPreset = byId('vocabulary-preset');
  vocabularyPreset.onchange = () => { byId('merge-vocabulary').disabled = !vocabularyPreset.value; };
  byId('merge-vocabulary').onclick = () => {
    const preset = catalog.vocabularies?.[vocabularyPreset.value]; if (!preset) return;
    const existing = new Set(['positive_labels','negative_labels'].flatMap(k => lines(ui.form.elements[`vocabulary_${k}`].value).map(term => term.toLowerCase())));
    let added = 0;
    for (const k of ['positive_labels','negative_labels']) {
      const field = ui.form.elements[`vocabulary_${k}`], extra = preset[k].filter(term => !existing.has(term.toLowerCase()));
      if (extra.length) {
        field.value += (field.value && !field.value.endsWith('\n') ? '\n' : '') + extra.join('\n');
        added += extra.length;
      }
    }
    if (added) markDirty();
    ui.message.textContent = added ? `${added} termes afegits al pla.` : 'El pla ja conté els termes del preset.';
    vocabularyPreset.value = '';
    vocabularyPreset.onchange();
  };
  const backupForm = byId('backup-project');
  const backupChoices = window.packageOptions(byId('backup-options'), () => selectedSlug,
    () => { backupForm.querySelector('[type=submit]').disabled = !backupChoices.ready() || !backupForm.elements.actor.value.trim(); });
  backupForm.oninput = () => { backupForm.querySelector('[type=submit]').disabled = !backupChoices.ready() || !backupForm.elements.actor.value.trim(); };
  byId('package-project').onclick = () => {
    if (!projectContainer()) return;
    byId('backup-context').textContent = `Còpia de la versió desada de «${projectContainer().name}», amb tots els seus plans.`;
    backupForm.reset(); backupChoices.reset(); backupForm.querySelector('.backup-location').textContent = '';
    backupForm.elements.actor.value = sessions.actor;
    backupForm.elements.actor.readOnly = Boolean(sessions.current?.member);
    byId('package-dialog').showModal(); refreshPeople(); backupChoices.estimate();
  };
  backupForm.onsubmit = async e => {
    e.preventDefault(); const form = e.target, status = form.querySelector('.backup-location'); if (form.inert || !backupChoices.ready()) return;
    form.inert = true; status.textContent = 'Empaquetant…';
    try { status.textContent = (await request(planRoute('/package'), {method:'POST',body:JSON.stringify({exported_by:form.elements.actor.value,mode:backupChoices.mode()})})).location; }
    catch(error) { status.textContent = error.message; } finally { form.inert = false; }
  };

  function resetPreflight() {
    validationRevision++;
    draftValidated = preflightReady = false;
    setBusy(ui.validate, false);
    if (ui.report.open) ui.report.close();
    ui.openReport.hidden = true;
    delete ui.actions.dataset.validation;
    ui.preflightGrid.replaceChildren();
    renderExecutionEstimate(null);
    clearValidationMarks();
  }

  ui.openReport.onclick = () => ui.report.showModal();

  function renderPreflight(result, { draft = false } = {}) {
    const statusLabels = { error: 'Error', warning: 'Avís', ok: 'Correcte' };
    const priority = { error: 0, warning: 1, ok: 2 };
    const checks = [...result.checks].sort((a, b) => priority[a.status] - priority[b.status]);
    ui.preflightGrid.replaceChildren(...checks.map(entry => {
      const row = document.createElement('li'), title = document.createElement('strong');
      const status = document.createElement('span'), message = document.createElement('p');
      row.dataset.status = entry.status;
      status.className = 'check-status'; status.textContent = statusLabels[entry.status] || entry.status;
      title.textContent = checkLabels[entry.name] || entry.name;
      message.textContent = entry.message;
      row.append(status, title, message);
      const target = entry.status === 'error' && correctionControl(entry.name);
      if (target) {
        const fix = document.createElement('button');
        fix.type = 'button'; fix.className = 'button compact'; fix.textContent = `Revisa: ${title.textContent}`;
        fix.onclick = () => { ui.report.close(); if (target === byId('project-view-link')) target.click(); else revealControl(target); };
        row.append(fix);
      }
      return row;
    }));
    renderExecutionEstimate(result.execution_estimate);
    preflightReady = !draft && result.ready;
    draftValidated = draft && result.ready;
    markPreflightErrors(result.checks);
    const errors = checks.filter(c => c.status === 'error'), warnings = checks.filter(c => c.status === 'warning');
    const seeds = `${result.selected_seed_count} ${result.selected_seed_count === 1 ? 'llavor seleccionada' : 'llavors seleccionades'}`;
    const verdict = !result.ready ? `No es pot executar. Revisa: ${errors.map(c => checkLabels[c.name] || c.name).join(', ')}.`
      : `${seeds}. ${draft ? 'Desa l’esborrany per poder executar-lo.' : 'Ja pots executar l’eixida.'}`;
    const notices = warnings.length ? ` · ${warnings.length} ${warnings.length === 1 ? 'avís' : 'avisos'}` : '';
    ui.actions.dataset.validation = result.ready ? 'ready' : 'blocked';
    ui.openReport.querySelector('span').textContent = `Informe (${checks.length})`;
    ui.openReport.title = `Comprovacions del pla (${checks.length}${notices})`;
    ui.openReport.hidden = false;
    byId('preflight-caption').textContent = `${draft ? 'Esborrany' : 'Configuració desada'} · ${seeds}${notices}`;
    ui.message.textContent = verdict;
    updateEditorState();
  }

  async function runPreflight() {
    if (projectPage || !selectedProject() || activeJob() || segmentLogic.isReadOnlyExecution(selectedProject()?.execution)) return;
    resetPreflight();
    const draft = dirty || freshPlan, revision = validationRevision;
    const route = planRoute(draft ? '/preflight-draft' : '/preflight');
    setBusy(ui.validate, true);
    try {
      const payload = draft ? {plan:inferencePayload(), ...(freshPlan ? {new_plan:nextPlanId()} : {})} : {};
      ui.message.textContent = 'Comprovant les entrades i els paràmetres…';
      updateEditorState();
      const result = await request(route, { method: 'POST', body: JSON.stringify(payload) });
      if (revision === validationRevision) renderPreflight(result, {draft});
    } catch (error) {
      if (revision === validationRevision) ui.message.textContent = `No s’ha pogut validar: ${error.message}`;
    } finally {
      if (revision === validationRevision) { setBusy(ui.validate, false); updateEditorState(); }
    }
  }

  async function saveProject({ validate = false } = {}) {
    if (projectPage ? projectContainer()?.data_locked : segmentLogic.isReadOnlyExecution(selectedProject()?.execution)) return false;
    let payload;
    try {
      payload = projectPage ? projectPayload() : inferencePayload();
      if (freshPlan && !ui.form.elements.draft_plan_name.value.trim()) {
        ui.form.elements.draft_plan_name.focus(); throw Error('Indica un nom per al pla nou.');
      }
    } catch (error) {
      ui.message.textContent = `Configuració no vàlida: ${error.message}`;
      return false;
    }
    ui.message.textContent = editorMode === "create" ? "Creant la configuració…" : "Desant els canvis…";
    const validateAfterSave = !projectPage && (validate || draftValidated);
    ui.form.inert = true;
    try {
      let route, method, body = payload;
      if (projectPage) {
        route = selectedSlug ? `/api/control/projects/${encodeURIComponent(selectedSlug)}` : '/api/control/projects';
        method = selectedSlug ? 'PUT' : 'POST';
      } else if (freshPlan) {
        route = planRoute('/calades'); method = 'POST';
        body = {id:nextPlanId(), name:ui.form.elements.draft_plan_name.value.trim(), source:selectedCalada,
          base_sha256:loadedHash, plan:payload};
      } else { route = planRoute('/calades/' + encodeURIComponent(selectedCalada)); method = 'PUT'; }
      const project = await request(route,{method, body:JSON.stringify(body)});
      if (project.session) await sessions.enter(project.slug,{adopt:project.session});
      forgetDraft(); selectedSlug = project.slug; selectedCalada = project.calada_id; freshPlan = false;
      editorMode = "edit";
      dirty = false;
      preflightReady = false;
      if (projectPage) {
        rememberProjectLocation();
        location.assign('/segment?' + new URLSearchParams({project:project.slug}));
        return true;
      }
      await refreshData({ selectSlug: project.slug });
      rememberProjectLocation();
      ui.message.textContent = 'Pla desat. Comprova’l abans d’executar.';
      if (validateAfterSave) await runPreflight();
      ui.form.inert = false;
      byId('run-heading').focus({preventScroll:true}); byId('run-heading').scrollIntoView({block:'start'});
      return true;
    } catch (error) {
      if (projectPage && projectContainer()) await refreshData({preserveForm:true}).catch(() => {});
      ui.message.textContent = error.message;
      return false;
    } finally {
      ui.form.inert = false;
    }
  }

  function openDuplicateDialog() {
    const project = selectedProject();
    if (!project) return;
    if (byId('project-picker').open) byId('project-picker').close();
    ui.duplicateForm.reset();
    ui.duplicateForm.elements.slug.value = `${project.slug}-variant`;
    ui.duplicateForm.elements.name.value = `${project.name || project.slug} · variant`;
    ui.duplicateForm.elements.description.value = project.description || "";
    ui.duplicateMessage.textContent = dirty
      ? "Es copiarà l’última configuració desada, no l’esborrany obert."
      : "";
    ui.duplicateDialog.showModal();
  }

  async function duplicateProject() {
    if (!selectedSlug || !ui.duplicateForm.reportValidity()) return;
    const payload = Object.fromEntries(new FormData(ui.duplicateForm).entries());
    ui.duplicateMessage.textContent = "Creant la configuració independent…";
    try {
      const project = await request(
        planRoute('/clone'),
        { method: "POST", body: JSON.stringify(payload) },
      );
      ui.duplicateDialog.close();
      await sessions.enter(project.slug,{adopt:project.session});
      forgetDraft(); selectedSlug = project.slug; selectedCalada = 'inicial'; returnToDraft = false;
      await refreshData({ selectSlug: project.slug });
      ui.message.textContent = "Variant creada a partir de la configuració desada.";
      rememberProjectLocation();
    } catch (error) {
      ui.duplicateMessage.textContent = error.message;
    }
  }

  async function executeProject(actor) {
    if (
      !preflightReady
      || dirty
      || !selectedSlug
      || segmentLogic.isReadOnlyExecution(selectedProject()?.execution)
    ) return;
    ui.execute.disabled = true;
    ui.message.textContent = "Iniciant l’execució en un subprocess…";
    try {
      await request("/api/control/jobs", {
        method: "POST",
        body: JSON.stringify({ project_slug: selectedSlug, calada_id:selectedCalada, operators:[actor] }),
      });
      preflightReady = false;
      await refreshData({ preserveForm: true });
      ui.message.textContent = "Execució iniciada. Pots deixar aquesta pestanya oberta.";
    } catch (error) {
      ui.message.textContent = error.message;
      updateEditorState();
    }
  }

  function markDirty() {
    if (
      !ui.editor.hidden
      && !(projectPage ? projectContainer()?.data_locked : segmentLogic.isReadOnlyExecution(selectedProject()?.execution))
    ) {
      dirty = true;
      resetPreflight();
      ui.message.textContent = "Hi ha canvis sense desar.";
      rememberDraft();
      updateEditorState();
    }
  }

  async function refreshData({ selectSlug = null, preserveForm = false } = {}) {
    const previousSelectedSlug = selectedSlug;
    [catalog, jobs] = await Promise.all([
      request("/api/control/catalog"),
      request("/api/control/jobs"),
    ]);
    const selectionChangedDuringRefresh = selectedSlug !== previousSelectedSlug;
    if (!modelControlsReady) { modelsPanel.render(); modelControlsReady = true; }
    vocabularyPreset.replaceChildren(new Option('Cap preset', ''), ...Object.entries(catalog.vocabularies || {}).map(
      ([key, value]) => new Option(value.label || key, key),
    ));
    vocabularyPreset.onchange();
    selectedSlug = segmentLogic.refreshedProjectSelection({
      selectionAtStart: previousSelectedSlug,
      currentSelection: selectedSlug,
      requestedSelection: selectSlug,
      projectSlugs: catalog.projects.map((project) => project.slug),
      creating: editorMode === "create",
    });
    if (!preserveForm && projectContainer() && !savedPlan() && !query.has('calada')) {
      selectedCalada = projectContainer().calades[0]?.calada_id || 'inicial';
    }
    if (!projectPage && selectedCalada === 'inicial' && projectContainer() && !projectContainer().calades.length) freshPlan = true;
    renderProjects();
    if (selectedProject() && editorMode !== "create") {
      if (
        !preserveForm
        || (!selectionChangedDuringRefresh && selectedSlug !== previousSelectedSlug)
      ) {
        populateProject(selectedProject());
      }
      else updateEditorState();
    } else updateEditorState();
  }

  async function refreshJobs() {
    if (jobsRefreshing) return;
    jobsRefreshing = true;
    try {
      const previousJobs = jobs;
      jobs = await request("/api/control/jobs");
      if (segmentLogic.completedJobTransition(previousJobs, jobs)) {
        await refreshData({ preserveForm: true });
        return;
      }
      if (JSON.stringify(previousJobs) !== JSON.stringify(jobs)) updateEditorState();
    } finally {
      jobsRefreshing = false;
    }
  }

  byId("import-project").addEventListener("click", () => {
    if (dirty) {
      byId("transfer-message").textContent = "Desa els canvis abans d’importar una campanya.";
      return;
    }
    byId("import-project-form").reset();
    byId("import-project-message").textContent = "";
    byId("import-project-dialog").showModal();
  });
  byId("cancel-import-project").addEventListener("click", () => {
    byId("import-project-dialog").close();
  });
  byId("import-project-dialog").addEventListener("cancel", (event) => {
    if (byId("submit-import-project").disabled) event.preventDefault();
  });
  byId("import-project-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = byId("submit-import-project");
    if (button.disabled) return;
    const file = byId("project-archive").files[0];
    if (!file) return;
    if (file.size > catalog.transfer_limit_bytes) {
      byId('import-project-message').textContent = `El fitxer supera el límit d’importació de ${segmentLogic.byteSize(catalog.transfer_limit_bytes)}.`;
      return;
    }
    button.disabled = true;
    byId("cancel-import-project").disabled = true;
    byId("import-project-message").textContent = 'Comprovant el paquet i restaurant la campanya…';
    try {
      const response = await fetch("/api/control/projects/import", {
        method: "POST", headers: { "Content-Type": "application/zip" }, body: file,
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "No s’ha pogut importar la campanya.");
      await sessions.enter(payload.slug,{adopt:payload.session});
      editorMode = "edit";
      forgetDraft(); selectedCalada = 'inicial'; returnToDraft = false;
      await refreshData({ selectSlug: payload.slug });
      rememberProjectLocation();
      byId("import-project-dialog").close();
      byId("transfer-message").textContent = `Paquet importat. La campanya «${payload.name || payload.slug}» ja és a la biblioteca.`;
    } catch (error) {
      byId("import-project-message").textContent = error.message;
    } finally {
      button.disabled = false;
      byId("cancel-import-project").disabled = false;
    }
  });

  byId("new-project").addEventListener("click", () => {
    if (dirty && !window.confirm("Descartar els canvis no desats?")) return;
    forgetDraft(); startNewProject();
  });
  Object.entries(resourceControls).forEach(([kind, control]) => {
    byId(control.detail).addEventListener("click", () => showResourceDetails(kind));
  });
  byId("close-resource-detail").addEventListener("click", () => ui.resourceDetailDialog.close());
  ui.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (ui.save.disabled || ui.save.getAttribute("aria-busy") === "true") return;
    setBusy(ui.save, true);
    updateEditorState();
    try {
      await saveProject();
    } finally {
      setBusy(ui.save, false);
      updateEditorState();
    }
  });
  ui.form.addEventListener("input", (event) => {
    clearControlValidation(event.target);
    sample.update();
    updateExecutionPlanSummary();
    if (!event.target.matches("[data-transient]")) markDirty();
    if (event.target.name === 'context_size_m') updateChipDimensions();
  });
  ui.form.addEventListener("change", (event) => {
    clearControlValidation(event.target);
    setConditionalFields();
    updateChipDimensions();
    if (["source_path", "source_layer"].includes(event.target.name)) {
      if (event.target.name === "source_path") clearLayerOptions("seeds");
      setSeedFieldOptions([]);
      byId("seed-dataset-summary").textContent = "Inspeccionant el dataset configurat…";
      inspectConfiguredValue(
        "seeds",
        ui.form.elements.source_path.value,
        ui.form.elements.source_layer.value,
      );
    }
    if (event.target.name === "context_path" && fieldValueOr("context_source_type", "disabled") === "local") {
      clearLayerOptions("context");
      setContextFieldOptions([]);
      byId("context-dataset-summary").textContent = "Inspeccionant el dataset configurat…";
      inspectConfiguredValue(
        "context",
        ui.form.elements.context_path.value,
        ui.form.elements.context_layer.value,
      );
    }
    if (!event.target.matches("[data-transient]")) markDirty();
  });
  window.addEventListener("beforeunload", (event) => {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });
  ui.validate.addEventListener('click', runPreflight);
  ui.duplicate.addEventListener("click", openDuplicateDialog);
  byId("cancel-duplicate").addEventListener("click", () => ui.duplicateDialog.close());
  ui.duplicateForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await duplicateProject();
  });
  ui.execute.addEventListener('click', () => {
    if (ui.execute.disabled) return;
    byId('launch-form').reset();
    byId('launch-actor').value = sessions.actor;
    byId('launch-actor').readOnly = Boolean(sessions.current?.member);
    refreshPeople();
    byId('launch-actor').setCustomValidity('');
    byId('launch-dialog').showModal();
  });
  byId('cancel-launch').onclick = () => byId('launch-dialog').close();
  byId('launch-actor').oninput = event => event.target.setCustomValidity('');
  byId('launch-form').onsubmit = async event => {
    event.preventDefault();
    const field = byId('launch-actor'), actor = field.value.trim();
    if (!actor) { field.setCustomValidity('Indica el teu nom.'); field.reportValidity(); return; }
    byId('launch-dialog').close();
    if (ui.execute.disabled) return;
    setBusy(ui.execute, true);
    try {
      await executeProject(actor);
    } finally {
      setBusy(ui.execute, false);
      updateEditorState();
    }
  };
  byId("browse-seeds").addEventListener("click", () => picker.open("seeds"));
  byId("browse-imagery").addEventListener("click", () => picker.open("imagery"));
  byId('clear-context').onclick = () => {
    ++inspectionTokens.context;
    clearResourceFields('context_sources'); fieldValue('context_source_type','disabled');
    legacyAuxiliary = false; byId('legacy-context-summary').hidden = true;
    delete inputMetadata.context_sources; markDirty();
  };
  byId("browse-context").addEventListener("click", () => picker.open("context"));
  byId("context-layer-select").addEventListener("change", (event) => {
    fieldValue("context_layer", event.target.value);
    setContextFieldOptions([]);
    byId("context-dataset-summary").textContent = "Inspeccionant la capa seleccionada…";
    inspectConfiguredValue(
      "context",
      ui.form.elements.context_path.value,
      event.target.value,
    );
  });
  byId("context-id-select").addEventListener("change", (event) => {
    fieldValue("context_id_attribute", event.target.value);
  });
  byId("filter-attribute").addEventListener("change", () => {
    updateFilterControls({ resetValue: true });
  });
  byId("configure-seed-selection").addEventListener("click", () => {
    byId('seed-selection-message').textContent = '';
    ui.seedSelectionDialog.showModal();
    regionPicker.sync();
    sample.update(true);
  });
  byId("close-seed-selection").addEventListener("click", () => {
    ui.seedSelectionDialog.close();
  });
  byId("accept-seed-selection").addEventListener("click", () => {
    try { regionPicker.value(); }
    catch (error) { byId('seed-selection-message').textContent = error.message; return; }
    ui.seedSelectionDialog.close();
  });
  byId("add-source-filter").addEventListener("click", () => {
    const attribute = byId("filter-attribute").value.trim();
    const type = seedFieldTypes[attribute] || "str";
    const boolean = type === "bool";
    const rawValue = (
      boolean ? byId("filter-boolean-value").value : byId("filter-value").value
    ).trim();
    if (!attribute || !rawValue) {
      byId('seed-selection-message').textContent = "Indica un camp i un valor per afegir el filtre.";
      return;
    }
    try {
      const filters = ui.form.elements.source_filters.value
        ? JSON.parse(ui.form.elements.source_filters.value)
        : {};
      let value = rawValue;
      if (type.startsWith("int") || type.startsWith("float")) {
        value = Number(rawValue);
        if (!Number.isFinite(value)) throw new Error(`El valor de ${attribute} ha de ser numèric.`);
      } else if (type === "bool") {
        if (!["true", "false"].includes(rawValue.toLowerCase())) {
          throw new Error(`El valor de ${attribute} ha de ser true o false.`);
        }
        value = rawValue.toLowerCase() === "true";
      }
      filters[attribute] = {
        operator: byId("filter-operator").value,
        value,
      };
      ui.form.elements.source_filters.value = JSON.stringify(filters);
      byId("filter-value").value = "";
      byId("filter-boolean-value").value = "";
      byId('seed-selection-message').textContent = '';
      markDirty();
      sample.update();
      updateExecutionPlanSummary();
    } catch (error) {
      byId('seed-selection-message').textContent = error.message;
    }
  });

  byId("request-delete").addEventListener("click", () => {
    byId("delete-project-name").textContent = selectedSlug;
    byId("delete-confirmation").value = "";
    byId("delete-message").textContent = "";
    byId("delete-dialog").showModal();
  });
  byId("cancel-delete").addEventListener("click", () => byId("delete-dialog").close());
  byId("delete-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const confirmation = byId("delete-confirmation").value;
    if (confirmation !== selectedSlug) {
      byId("delete-message").textContent = "El slug no coincideix.";
      return;
    }
    try {
      await request(`/api/control/projects/${encodeURIComponent(selectedSlug)}`, {
        method: "DELETE",
        body: JSON.stringify({ confirmation }),
      });
      dirty = false;
      editorMode = "edit";
      selectedSlug = null;
      byId("delete-dialog").close();
      startNewProject();
      await refreshData();
    } catch (error) {
      byId("delete-message").textContent = error.message;
    }
  });

  picker.load();
  const requestedProject = new URLSearchParams(window.location.search).get("project");
  const openingRevision = validationRevision;
  if (!requestedProject) editorMode = 'create';
  document.querySelector('.project-menu').addEventListener('click', event => {
    if (event.target.closest('a') && dirty && !window.confirm('Descartar els canvis no desats?')) event.preventDefault();
  });
  refreshData({ selectSlug: requestedProject }).then(() => {
    const url = new URL(location.href), action = url.searchParams.get('action');
    if (!requestedProject) {
      if (openingRevision !== validationRevision || dirty || selectedSlug || document.querySelector('dialog[open], .guide-drawer:popover-open')) return;
      startNewProject();
    }
    if (requestedProject && !selectedProject()) {
      ui.empty.querySelector('.empty-state').textContent = 'Aquesta eixida no està disponible. Tria Campanyes per obrir-ne una.';
    } else if ((!action || action === 'projects') && restoreDraft() && !action) return;
    if (projectPage && !requestedProject && !action) suggestOpeningDraft();
    if (url.searchParams.has('blocked')) ui.message.textContent = 'Aquesta fase encara no està disponible per a l’eixida seleccionada.';
    if (!['new','import','clone','projects'].includes(action)) return;
    url.searchParams.delete('action'); history.replaceState(null, '', url);
    byId(({new:'new-project',import:'import-project',clone:'duplicate-project',projects:'open-projects'})[action]).click();
  }).catch((error) => {
    ui.empty.querySelector(".empty-state").textContent = error.message;
  });
  window.setInterval(() => refreshJobs().catch(() => {}), 3000);
  // A plan may have been saved in another tab, or while this page was in bfcache.
  function refreshProjectLock() {
    refreshPeople();
    if (projectPage && selectedSlug && !ui.form.inert) refreshData({preserveForm:true}).catch(() => {});
  }
  window.addEventListener('focus', refreshProjectLock);
  window.addEventListener('pageshow', event => { if (event.persisted) refreshProjectLock(); });
})();
