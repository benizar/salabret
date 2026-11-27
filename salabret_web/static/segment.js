(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const segmentLogic = window.SalabretSegmentLogic;
  const svgNamespace = "http://www.w3.org/2000/svg";
  function iconElement(name) {
    const icon = document.createElementNS(svgNamespace, "svg");
    icon.classList.add("ui-icon");
    icon.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(svgNamespace, "use");
    use.setAttribute("href", `#icon-${name}`);
    icon.append(use);
    return icon;
  }

  function setIconLabel(element, name, label) {
    element.classList.add("button-with-icon");
    const text = document.createElement("span");
    text.textContent = label;
    element.replaceChildren(iconElement(name), text);
    return element;
  }

  function setBusy(element, busy) {
    element.classList.toggle("busy", busy);
    element.setAttribute("aria-busy", String(busy));
  }

  const ui = {
    form: byId("project-form"),
    editor: byId("editor-panel"),
    empty: byId("empty-panel"),
    danger: byId("danger-panel"),
    projectSelect: byId("project-select"),
    openReview: byId("segment-open-review"),
    openAnalysis: byId("segment-open-analysis"),
    message: byId("project-message"),
    preflightGrid: byId("preflight-grid"),
    execute: byId("execute-project"),
    executionPanel: byId("execution-panel"),
    executionState: byId("execution-state"),
    executionSummary: byId("execution-summary"),
    executionModels: byId("execution-models"),
    executionActions: byId("execution-actions"),
    jobLog: byId("job-log"),
    spatialDialog: byId("spatial-dialog"),
    spatialEntries: byId("spatial-entries"),
    spatialInspection: byId("spatial-inspection"),
    spatialMessage: byId("spatial-message"),
    resourceDialog: byId("resource-dialog"),
    resourceForm: byId("resource-form"),
    resourceMessage: byId("resource-message"),
    resourceConfigEditor: byId("resource-config-editor"),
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
    operatorList: byId("run-operators"),
    operatorDialog: byId("operator-dialog"),
    operatorForm: byId("operator-form"),
    operatorName: byId("operator-name"),
    operatorError: byId("operator-error"),
    save: byId("save-project"),
    validate: byId("validate-project"),
  };

  let catalog = { models: [], projects: [], external_workspaces: [] };
  let jobs = [];
  let selectedSlug = null;
  let editorMode = "edit";
  let dirty = false;
  let preflightReady = false;
  let draftValidated = false;
  let modelControlsReady = false;
  let resourceKind = null;
  let spatialCatalog = { roots: [], formats: [] };
  let spatialTarget = null;
  let spatialLocation = { rootId: null, path: "", parent: null };
  let inspectedDataset = null;
  let seedFieldTypes = {};
  let expandedLogJobId = null;
  let jobsRefreshing = false;
  let runOperators = [];
  const inspectionTokens = { seeds: 0, context: 0 };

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
    const response = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }
    return response.status === 204 ? null : response.json();
  }

  function replaceOptions(element, values, selected = "") {
    element.replaceChildren(...values.map(({ value, label }) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      option.selected = value === selected;
      return option;
    }));
  }

  function renderOperators(selected = "") {
    const options = runOperators.length
      ? runOperators.map((operator) => ({ value: operator, label: operator }))
      : [{ value: "", label: "Cap operador indicat" }];
    replaceOptions(ui.operatorList, options, runOperators.includes(selected) ? selected : options[0].value);
    byId("operator-remove").disabled = !runOperators.length;
  }

  function setOperators(values) {
    runOperators = segmentLogic.normalizeOperators(values || []);
    renderOperators();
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

  function selectableLayers(target, layers) {
    return segmentLogic.selectableLayers(target, layers);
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

  function selectedInspectedLayer() {
    const name = byId("spatial-layer").value;
    return inspectedDataset?.layers.find((layer) => layer.name === name) || null;
  }

  function renderSpatialLayer() {
    const layer = selectedInspectedLayer();
    if (!layer) return;
    byId("spatial-layer-summary").textContent = [
      layer.geometry || "geometria desconeguda",
      layer.crs || "CRS no declarat",
      layer.driver,
    ].filter(Boolean).join(" · ");
    byId("spatial-fields").replaceChildren(...(layer.fields || []).map((field) => {
      const tag = document.createElement("span");
      tag.textContent = `${field.name} · ${field.type}`;
      return tag;
    }));
  }

  function renderSpatialInspection(payload) {
    inspectedDataset = payload;
    ui.spatialInspection.hidden = false;
    byId("spatial-dataset-name").textContent = payload.dataset.name;
    byId("spatial-layer").parentElement.hidden = Boolean(payload.raster);
    if (payload.raster) {
      const raster = payload.raster;
      byId("spatial-layer-summary").textContent = `${raster.width} × ${raster.height} · ${raster.bands} bandes · ${raster.crs || "sense CRS"} · ${raster.dependencies} fitxers`;
      byId("spatial-fields").replaceChildren();
      byId("use-spatial-dataset").disabled = !raster.crs || raster.bands < 3;
      return;
    }
    const layers = selectableLayers(spatialTarget, payload.layers);
    replaceOptions(
      byId("spatial-layer"),
      layers.map((layer) => ({
        value: layer.name,
        label: `${layer.name} · ${layer.geometry} · ${layer.crs || "CRS no declarat"}`,
      })),
    );
    byId("use-spatial-dataset").disabled = !layers.length;
    if (!layers.length) {
      byId("spatial-layer-summary").textContent = spatialTarget === "seeds"
        ? "Sense capes de punts"
        : "Sense capes geomètriques";
      byId("spatial-fields").replaceChildren();
    }
    renderSpatialLayer();
  }

  async function inspectSpatial(rootId, path) {
    ui.spatialMessage.textContent = "Llegint capes i camps…";
    ui.spatialInspection.hidden = true;
    try {
      const payload = await request("/api/control/spatial/inspect", {
        method: "POST",
        body: JSON.stringify({ root_id: rootId, path, kind: spatialTarget === "imagery" ? "raster" : "vector" }),
      });
      renderSpatialInspection(payload);
      if (payload.raster) {
        ui.spatialMessage.textContent = "Ràster local; completa l’any, el producte i l’atribució en la fitxa del recurs.";
        return;
      }
      const count = selectableLayers(spatialTarget, payload.layers).length;
      ui.spatialMessage.textContent = count
        ? `${count} capa o capes geomètriques compatibles.`
        : spatialTarget === "seeds"
          ? "El dataset no conté capes de punts."
          : "El dataset no conté capes geomètriques.";
    } catch (error) {
      ui.spatialMessage.textContent = error.message;
    }
  }

  function spatialEntryButton(entry) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `spatial-entry ${entry.kind}`;
    const name = document.createElement("b");
    name.textContent = entry.name;
    const detail = document.createElement("span");
    detail.textContent = entry.kind === "directory" ? "Carpeta" : entry.format;
    button.append(name, detail);
    button.addEventListener("click", () => {
      if (entry.kind === "directory") browseSpatialDirectory(spatialLocation.rootId, entry.path);
      else inspectSpatial(spatialLocation.rootId, entry.path);
    });
    return button;
  }

  async function browseSpatialDirectory(rootId, path = "") {
    ui.spatialMessage.textContent = "Carregant la carpeta…";
    ui.spatialInspection.hidden = true;
    try {
      const params = new URLSearchParams({ root_id: rootId, path, kind: spatialTarget === "imagery" ? "raster" : "vector" });
      const payload = await request(`/api/control/spatial/entries?${params}`);
      spatialLocation = {
        rootId: payload.root_id,
        path: payload.path,
        parent: payload.parent,
      };
      byId("spatial-root").value = payload.root_id;
      byId("spatial-path").textContent = `/${payload.path}`;
      byId("spatial-parent").disabled = payload.parent == null;
      const entries = payload.entries.map(spatialEntryButton);
      if (!entries.length) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        empty.textContent = "No hi ha datasets compatibles en aquesta carpeta.";
        entries.push(empty);
      }
      ui.spatialEntries.replaceChildren(...entries);
      ui.spatialMessage.textContent = `${payload.entries.length} entrades compatibles.`;
    } catch (error) {
      ui.spatialMessage.textContent = error.message;
    }
  }

  async function loadSpatialCatalog() {
    spatialCatalog = await request("/api/control/spatial/roots");
    replaceOptions(
      byId("spatial-root"),
      spatialCatalog.roots.map((root) => ({ value: root.id, label: root.label })),
    );
    byId("spatial-formats").textContent = `Formats: ${spatialCatalog.formats
      .map((format) => `${format.name} (${format.extensions.join(", ")})`).join(" · ")}`;
  }

  async function openSpatialBrowser(target) {
    spatialTarget = target;
    const formats = target === "imagery" ? spatialCatalog.raster_formats : spatialCatalog.formats;
    byId("spatial-formats").textContent = `Formats: ${(formats || []).map((entry) => entry.name).join(" · ")}`;
    inspectedDataset = null;
    byId("spatial-dialog-title").textContent = target === "imagery" ? "Selecciona VRT, GeoTIFF o JP2" : target === "seeds"
      ? "Selecciona les llavors"
      : "Selecciona la font d’entorn";
    ui.spatialInspection.hidden = true;
    ui.spatialMessage.textContent = "";
    ui.spatialDialog.showModal();
    if (!spatialCatalog.roots.length) {
      ui.spatialEntries.replaceChildren();
      ui.spatialMessage.textContent = "No hi ha arrels d’entrada configurades al servidor.";
      return;
    }
    const rootId = spatialLocation.rootId || spatialCatalog.roots[0].id;
    await browseSpatialDirectory(rootId, spatialLocation.rootId === rootId ? spatialLocation.path : "");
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
      if (setSource) {
        fieldValue("source_path", payload.dataset.value);
      }
      fieldValue("source_layer", layer.name);
      if (layer.crs) fieldValue("source_crs", layer.crs);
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

  async function inspectConfiguredValue(target, value, layerName) {
    if (!value) return;
    const token = ++inspectionTokens[target];
    const summary = target === "seeds"
      ? byId("seed-dataset-summary")
      : byId("context-dataset-summary");
    summary.textContent = "Carregant capes, geometries i CRS…";
    try {
      const payload = await request("/api/control/spatial/inspect", {
        method: "POST",
        body: JSON.stringify({ value }),
      });
      if (inspectionTokens[target] === token) {
        applyInspectedMetadata(target, payload, layerName, { setSource: false });
      }
    } catch (_error) {
      // Existing project-relative or external values may not belong to browser roots.
      if (inspectionTokens[target] === token) {
        summary.textContent = "El dataset no es pot inspeccionar des de les arrels configurades.";
      }
    }
  }

  const selectedProject = () => catalog.projects.find(
    (project) => project.slug === selectedSlug,
  );
  const projectJobs = () => jobs.filter((job) => job.project_slug === selectedSlug);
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

  function parameterField(model, name, schema) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.dataset.modelParameter = model.name;
    input.dataset.parameterName = name;
    input.dataset.parameterType = schema.type;
    if (schema.type === "boolean") {
      label.className = "check-field parameter-check";
      input.type = "checkbox";
      input.checked = Boolean(schema.default);
      label.append(input, document.createTextNode(schema.label || name));
      return label;
    }
    label.className = "field";
    const title = document.createElement("span");
    title.textContent = schema.label || name;
    input.type = "number";
    input.value = String(schema.default);
    if (schema.minimum != null) input.min = String(schema.minimum);
    if (schema.maximum != null) input.max = String(schema.maximum);
    if (schema.step != null) input.step = String(schema.step);
    label.append(title, input);
    return label;
  }

  function parameterDetails(model) {
    const details = document.createElement("details");
    details.className = "model-parameters";
    const summary = document.createElement("summary");
    summary.textContent = "Configuració del model";
    const grid = document.createElement("div");
    grid.className = "parameter-grid";
    const validationOnly = new Set([
      "clear_proposal_score",
      "validator_score_threshold",
      "minimum_positive_score",
      "minimum_positive_negative_ratio",
    ]);
    Object.entries(model.configurable_parameters || {}).forEach(([name, schema]) => {
      if (validationOnly.has(name)) return;
      grid.append(parameterField(model, name, schema));
    });
    details.append(summary, grid);
    return details;
  }

  function modelHeading(model) {
    const header = document.createElement("header");
    const identity = document.createElement("div");
    const title = document.createElement("h4");
    title.className = "heading-with-icon";
    const titleText = document.createElement("span");
    titleText.textContent = model.label;
    title.append(iconElement("models"), titleText);
    const summary = document.createElement("p");
    summary.textContent = model.summary;
    const tags = document.createElement("div");
    tags.className = "model-tags";
    [
      model.kind === "specialized" ? "Propostes especialitzades" : "Evidència contrastiva",
      model.kind === "specialized"
        ? model.native_masks ? "Màscares natives" : "Màscara amb el segmentador configurat"
        : "Sense màscares",
    ].forEach((label) => {
      const tag = document.createElement("span");
      tag.className = "model-tag";
      tag.textContent = label;
      tags.append(tag);
    });
    identity.append(title, summary, tags);
    if (model.provenance?.model_card) {
      const origin = document.createElement("p");
      const link = document.createElement("a");
      link.href = model.provenance.model_card;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = `Fitxa i procedència · ${model.provenance.publisher}`;
      origin.append(link);
      const artifact = document.createElement("p");
      artifact.className = "model-input-note";
      artifact.textContent = `${model.download?.model_name || ""}${model.download?.revision ? ` · revisió ${model.download.revision.slice(0, 12)}` : ""}`;
      identity.append(origin, artifact);
    }
    header.append(identity);
    return header;
  }

  function modelInputNote(model) {
    const note = document.createElement("p");
    note.className = "model-input-note";
    note.dataset.modelInputNote = model.name;
    return note;
  }

  function updateModelInputNotes() {
    const resolution = ui.form.elements.resolution_m?.value;
    catalog.models.forEach((model) => {
      const note = document.querySelector(`[data-model-input-note="${model.name}"]`);
      if (!note) return;
      const parameters = {};
      document.querySelectorAll(`[data-model-parameter="${model.name}"]`).forEach((input) => {
        parameters[input.dataset.parameterName] = input.type === "checkbox"
          ? input.checked
          : Number(input.value);
      });
      const preprocessing = model.input_preprocessing || {};
      if (preprocessing.mode === "short_long_resize") {
        const shortestInput = document.querySelector(
          `[data-model-parameter="${model.name}"][data-parameter-name="${preprocessing.shortest_edge_parameter}"]`,
        );
        const longestInput = document.querySelector(
          `[data-model-parameter="${model.name}"][data-parameter-name="${preprocessing.longest_edge_parameter}"]`,
        );
        if (shortestInput && longestInput) {
          shortestInput.max = longestInput.value;
          longestInput.min = shortestInput.value;
        }
      }
      note.textContent = segmentLogic.modelInputDescription(model, resolution, parameters);
    });
  }

  function renderModelControls() {
    byId("planned-models").replaceChildren(...(catalog.model_manifests || [])
      .filter((record) => record.status !== "ready")
      .map((record) => {
        const entry = document.createElement("p");
        const link = document.createElement("a");
        link.href = record.provenance.model_card;
        link.textContent = record.label;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        entry.append(link, document.createTextNode(` · Pendent d’integració: ${record.blocking_reason}`));
        return entry;
      }));
    const specialized = catalog.models.filter((model) => model.kind === "specialized");
    byId("specialized-models").replaceChildren(...specialized.map((model) => {
      const card = document.createElement("article");
      card.className = "model-config-card specialized";
      card.dataset.modelCard = model.name;
      const proposal = document.createElement("label");
      proposal.className = "check-field evidence-toggle";
      const proposalInput = document.createElement("input");
      proposalInput.type = "checkbox";
      proposalInput.dataset.proposalModel = model.name;
      proposal.append(proposalInput, document.createTextNode("Inclou com a proposta"));
      card.append(
        modelHeading(model),
        proposal,
        modelInputNote(model),
        parameterDetails(model),
      );
      return card;
    }));

    const zeroShot = catalog.models.filter((model) => model.kind === "zero_shot");
    byId("zero-shot-model-summary").textContent = `${zeroShot.length} models integrats. Tots es mostren encara que no estiguen seleccionats; calibra cada arquitectura per separat.`;
    byId("zero-shot-models").replaceChildren(...zeroShot.map((model) => {
      const card = document.createElement("article");
      card.className = "model-config-card zero-shot";
      card.dataset.modelCard = model.name;
      const heading = modelHeading(model);
      const evidence = document.createElement("label");
      evidence.className = "check-field evidence-toggle";
      const evidenceInput = document.createElement("input");
      evidenceInput.type = "checkbox";
      evidenceInput.dataset.evidenceModel = model.name;
      evidence.append(evidenceInput, document.createTextNode("Inclou com a evidència"));

      card.append(
        heading,
        evidence,
        modelInputNote(model),
        parameterDetails(model),
      );
      return card;
    }));
    modelControlsReady = true;
    updateModelInputNotes();
  }

  const resourceKindLabels = {
    seed_sources: "Paquet de llavors",
    imagery_sources: "Font d’imatgeria",
    context_sources: "Font d’entorn",
  };
  const resourceFieldDefinitions = {
    seed_sources: [
      { name: "source_path", label: "Fitxer SIG", required: true, wide: true },
      { name: "source_layer", label: "Capa de punts", required: true },
      { name: "source_crs", label: "CRS de les llavors", required: true },
    ],
    imagery_sources: [
      {
        name: "imagery_type", label: "Tipus de font", required: true, type: "select",
        options: [["mgrs_1k_wms", "WMS · cache MGRS d’1 km"], ["coord_1k_wms", "WMS · cache oficial COORD_1K (anterior)"], ["wms", "Servei WMS directe"], ["geotiff_collection", "Fitxers GeoTIFF/JP2"]],
      },
      { name: "imagery_name", label: "Nom intern", required: true },
      { name: "imagery_provider", label: "Proveïdor", required: true },
      { name: "imagery_product", label: "Producte", required: true },
      { name: "imagery_year", label: "Data / edició", required: true },
      { name: "imagery_crs", label: "CRS", required: true },
      { name: "resolution_m", label: "Resolució (m/px)", required: true, type: "number", min: "0.000001" },
      { name: "minimum_coverage", label: "Cobertura mínima", required: true, type: "number", min: "0", max: "1" },
      { name: "wms_url", label: "URL WMS", wide: true },
      { name: "wms_layer", label: "Capa WMS" },
      { name: "wms_version", label: "Versió WMS" },
      { name: "imagery_folders", label: "Fitxers VRT/GeoTIFF/JP2 o carpetes, una ruta per línia", type: "textarea", wide: true },
      { name: "imagery_attribution", label: "Atribució", required: true, wide: true },
      { name: "imagery_license", label: "Llicència", required: true },
    ],
    context_sources: [
      {
        name: "context_source_type", label: "Tipus de font", required: true, type: "select",
        options: [
          ["local", "Fitxer vectorial local"],
           ["wfs", "Servei WFS de context"],
           ["ogc_api_features", "OGC API Features"],
           ["extent_wfs", "Servei WFS d’agrupació i extensió"],
           ["extent_local", "Parcel·les locals d’agrupació i extensió"],
         ],
      },
      { name: "context_name", label: "Nom visible", required: true },
      { name: "context_buffer_m", label: "Buffer de consulta (m)", required: true, type: "number", min: "0" },
      { name: "context_spatial_predicate", label: "Predicat espacial", required: true, type: "select", options: [["intersects", "Intersects"], ["within", "Within"], ["covered_by", "Covered by"], ["touches", "Touches"]] },
      { name: "context_path", label: "Fitxer vectorial", wide: true },
      { name: "context_service_url", label: "URL del servei", wide: true },
      { name: "context_layer", label: "Capa / typeName", required: true },
      { name: "context_id_attribute", label: "Atribut ID opcional" },
      { name: "context_filter", label: "Filtre CQL2 opcional", wide: true },
      { name: "context_margin_m", label: "Marge de l’extensió (m)", type: "number", min: "0" },
      { name: "context_attribution", label: "Atribució", required: true, wide: true },
      { name: "context_license", label: "Llicència", required: true },
    ],
  };
  const resourceControls = {
    seed_sources: {
      select: "seed-resource", detail: "view-seed-resource", note: "seed-resource-note",
    },
    imagery_sources: {
      select: "imagery-resource", detail: "view-imagery-resource", note: "imagery-resource-note",
    },
    context_sources: {
      select: "context-resource", detail: "view-context-resource", note: "context-resource-note",
    },
  };

  function resourceEntries(kind) {
    return catalog.resource_catalogs?.[kind] || [];
  }

  function populateResourceSelectors() {
    Object.entries(resourceControls).forEach(([kind, control]) => {
      const selector = byId(control.select);
      const previous = selector.value;
      const missingResource = previous
        && !["__disabled__", "__snapshot__"].includes(previous)
        && !resourceEntries(kind).some((resource) => resource.id === previous);
      const values = [
        { value: "", label: "Selecciona un recurs" },
        ...(kind === "context_sources"
          ? [{ value: "__disabled__", label: "Sense font d’entorn" }]
          : []),
        ...resourceEntries(kind).map((resource) => ({
          value: resource.id,
          label: `${resource.label}${resource.default ? " · per defecte" : ""}`,
        })),
      ];
      if (previous === "__snapshot__" || missingResource) {
        values.push({ value: "__snapshot__", label: "Font personalitzada · fora del catàleg" });
      }
      const selected = missingResource ? "__snapshot__" : previous;
      replaceOptions(selector, values, values.some((option) => option.value === selected) ? selected : "");
      updateResourceControl(kind);
    });
  }

  function ensureSnapshotOption(kind) {
    const selector = byId(resourceControls[kind].select);
    if (![...selector.options].some((option) => option.value === "__snapshot__")) {
      const option = document.createElement("option");
      option.value = "__snapshot__";
      option.textContent = "Font personalitzada · fora del catàleg";
      selector.append(option);
    }
  }

  function updateResourceControl(kind) {
    const control = resourceControls[kind];
    const identifier = byId(control.select).value;
    const resource = resourceEntries(kind).find((entry) => entry.id === identifier);
    byId(control.detail).disabled = !resource
      && identifier !== "__snapshot__"
      && identifier !== "__disabled__";
    if (resource) {
      byId(control.note).textContent = resource.description || resource.label;
    } else if (identifier === "__snapshot__") {
      byId(control.note).textContent = "La font actual no coincideix amb el catàleg. Pots executar la configuració o afegir la font com a recurs reutilitzable.";
    } else if (identifier === "__disabled__") {
      byId(control.note).textContent = "Aquesta configuració no consultarà cap font d’entorn.";
    } else {
      byId(control.note).textContent = "Selecciona un recurs del catàleg.";
    }
    const summaryId = kind === "imagery_sources" ? "imagery-resource-summary"
      : kind === "context_sources" ? "context-resource-summary" : null;
    if (summaryId) {
      const presentation = segmentLogic.resourcePresentation(kind, resourceConfig(kind));
      const summary = byId(summaryId);
      summary.replaceChildren();
      presentation.rows.forEach(([label, value]) => {
        const row = document.createElement("div");
        const term = document.createElement("dt");
        const detail = document.createElement("dd");
        term.textContent = label;
        detail.textContent = value;
        row.append(term, detail);
        summary.append(row);
      });
      if (identifier === "__snapshot__") {
        const option = [...byId(control.select).options].find((entry) => entry.value === identifier);
        if (option) option.textContent = `${presentation.title} · configuració pròpia`;
        byId(control.note).textContent = "Font configurada i desada en aquest projecte. El resum mostra els valors que s’executen; no coincideix exactament amb una entrada del catàleg.";
      }
    }
  }

  function clearResourceFields(kind) {
    resourceFieldDefinitions[kind].forEach(({ name }) => fieldValue(name, ""));
  }

  function configuredResourceValues(kind, config) {
    const supported = new Set(resourceFieldDefinitions[kind].map(({ name }) => name));
    return Object.fromEntries(
      Object.entries(config || {}).filter(([name]) => supported.has(name)),
    );
  }

  function applyResource(kind, identifier, { changed = true } = {}) {
    const resource = resourceEntries(kind).find((entry) => entry.id === identifier);
    if (!resource) return;
    clearResourceFields(kind);
    Object.entries(configuredResourceValues(kind, resource.config)).forEach(([name, value]) => {
      fieldValue(name, Array.isArray(value) ? value.join("\n") : value);
    });
    updateResourceControl(kind);
    setConditionalFields();
    updateChipDimensions();
    if (kind === "seed_sources") {
      inspectConfiguredValue("seeds", resource.config.source_path, resource.config.source_layer);
    }
    if (
      kind === "context_sources"
      && ["local", "extent_local"].includes(resource.config.context_source_type)
    ) {
      inspectConfiguredValue("context", resource.config.context_path, resource.config.context_layer);
    }
    if (changed) markDirty();
  }

  function matchingResource(kind) {
    const current = resourceConfig(kind);
    return resourceEntries(kind).find((resource) => (
      segmentLogic.resourceConfigMatches(
        current,
        configuredResourceValues(kind, resource.config),
        kind === "context_sources" ? ["context_name"] : [],
      )
    ));
  }

  function syncResourceSelection(kind) {
    const selector = byId(resourceControls[kind].select);
    if (kind === "context_sources" && fieldValueOr("context_source_type", "disabled") === "disabled") {
      selector.value = "__disabled__";
    } else {
      const resource = matchingResource(kind);
      if (resource) selector.value = resource.id;
      else {
        ensureSnapshotOption(kind);
        selector.value = "__snapshot__";
      }
    }
    updateResourceControl(kind);
  }

  function selectResource(kind) {
    const identifier = byId(resourceControls[kind].select).value;
    if (!identifier) {
      updateResourceControl(kind);
      return;
    }
    if (identifier === "__disabled__") {
      clearResourceFields(kind);
      fieldValue("context_source_type", "disabled");
      setConditionalFields();
      markDirty();
      updateResourceControl(kind);
    } else if (identifier !== "__snapshot__") {
      applyResource(kind, identifier);
    }
  }

  function applyDefaultResources() {
    Object.keys(resourceControls).forEach((kind) => {
      const resource = resourceEntries(kind).find((entry) => entry.default);
      if (!resource) return;
      byId(resourceControls[kind].select).value = resource.id;
      applyResource(kind, resource.id, { changed: false });
    });
  }

  function setConditionalFields() {
    const imageryType = fieldValueOr("imagery_type", "mgrs_1k_wms");
    document.querySelectorAll(".wms-field").forEach((field) => {
      field.hidden = !["mgrs_1k_wms", "coord_1k_wms", "wms"].includes(imageryType);
    });
    document.querySelectorAll(".local-imagery-field").forEach((field) => {
      field.hidden = imageryType !== "geotiff_collection";
    });
    const contextSource = fieldValueOr("context_source_type", "disabled");
    const extentSource = isExtentContext(contextSource);
    const contextEnabled = contextSource !== "disabled";
    document.querySelectorAll(".context-fields > *").forEach((field) => {
      field.hidden = !segmentLogic.contextControlVisible(field.classList, contextSource);
    });
    document.querySelectorAll(".context-id-field").forEach((field) => {
      field.classList.toggle("span-2", !extentSource);
    });
    byId("context-service-label").textContent = contextSource === "ogc_api_features"
      ? "URL de la col·lecció OGC API Features"
      : "URL del servei WFS";
    const buildingSource = fieldValueOr("building_source", "disabled");
    document.querySelectorAll(".building-remote").forEach((field) => {
      field.hidden = buildingSource !== "ogc_api_features";
    });
    const selectionMode = fieldValueOr("selection_mode", "all");
    document.querySelectorAll(".count-field").forEach((field) => {
      field.hidden = selectionMode !== "count";
    });
    document.querySelectorAll(".fids-field").forEach((field) => {
      field.hidden = selectionMode !== "fids";
    });
    const strategy = fieldValueOr("selection_strategy", "source_order");
    document.querySelectorAll(".strategy-field").forEach((field) => {
      field.hidden = selectionMode !== "count";
    });
    document.querySelectorAll(".random-field").forEach((field) => {
      field.hidden = selectionMode !== "count" || strategy !== "random";
    });
    document.querySelectorAll(".stratify-field").forEach((field) => {
      field.hidden = strategy !== "random" || selectionMode !== "count";
    });
    updateSeedSelectionSummary();
    updateExecutionPlanSummary();
  }

  function seedSelectionDescription() {
    const selectionMode = fieldValueOr("selection_mode", "all");
    let title = "Totes les llavors filtrades";
    let method = "Ordre de la font";
    if (selectionMode === "count") {
      const count = fieldValueOr("count", "?");
      title = `${count} llavors`;
      const strategy = ui.form.elements.selection_strategy;
      method = strategy.selectedOptions[0]?.textContent || "Estratègia no definida";
    } else if (selectionMode === "fids") {
      const fids = String(fieldValueOr("source_fids", ""))
        .split(",")
        .map((value) => value.trim())
        .filter(Boolean);
      title = fids.length ? `${fids.length} FID${fids.length === 1 ? "" : "s"} concret${fids.length === 1 ? "" : "s"}` : "FIDs concrets";
      method = fids.length ? fids.join(", ") : "Encara no se n’ha indicat cap";
    }
    let filterCount = 0;
    try {
      filterCount = Object.keys(JSON.parse(fieldValueOr("source_filters", "{}"))).length;
    } catch (_error) {
      method = `${method} · filtres JSON pendents de corregir`;
    }
    const filters = filterCount
      ? `${filterCount} filtre${filterCount === 1 ? "" : "s"}`
      : "sense filtres";
    return { title, detail: `${method} · ${filters}` };
  }

  function summaryItem(label, title, detail) {
    const item = document.createElement("div");
    item.className = "execution-plan-item";
    const name = document.createElement("span");
    name.textContent = label;
    const value = document.createElement("b");
    value.textContent = title;
    const note = document.createElement("small");
    note.textContent = detail;
    item.append(name, value, note);
    return item;
  }

  function updateSeedSelectionSummary() {
    const selection = seedSelectionDescription();
    const label = document.createElement("span");
    label.textContent = "Mostra seleccionada";
    const title = document.createElement("b");
    title.textContent = selection.title;
    const detail = document.createElement("small");
    detail.textContent = selection.detail;
    ui.seedSelectionSummary.replaceChildren(label, title, detail);
  }

  function updateExecutionPlanSummary() {
    const selection = seedSelectionDescription();
    const selectedModels = [
      ...document.querySelectorAll("[data-proposal-model]:checked, [data-evidence-model]:checked"),
    ]
      .map((input) => catalog.models.find((model) => (
        model.name === (input.dataset.proposalModel || input.dataset.evidenceModel)
      )))
      .filter(Boolean);
    const modelLabels = selectedModels.map((model) => model.label);
    const prepareOnly = Boolean(ui.form.elements.prepare_only?.checked);
    ui.executionPlanSummary.replaceChildren(
      summaryItem("Mostra", selection.title, selection.detail),
      summaryItem(
        "Models actius",
        `${modelLabels.length} model${modelLabels.length === 1 ? "" : "s"}`,
        modelLabels.join(" · ") || "Cap model configurat",
      ),
      summaryItem(
        "Revisió",
        prepareOnly ? "Només preparació" : "Prioritat, no filtre",
        prepareOnly
          ? "No s’executaran els models."
          : "Totes les màscares candidates; confiança alta, mitjana o baixa.",
      ),
    );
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

  function updateChipDimensions() {
    updateModelInputNotes();
  }

  function setParameterValues(project) {
    document.querySelectorAll("[data-model-parameter]").forEach((input) => {
      const model = input.dataset.modelParameter;
      const parameter = input.dataset.parameterName;
      const value = project?.effective_model_settings?.[model]?.parameters?.[parameter]
        ?? catalog.models.find((item) => item.name === model)?.defaults?.[parameter];
      if (input.type === "checkbox") input.checked = Boolean(value);
      else input.value = value ?? "";
    });
  }

  function populateProject(project) {
    clearValidationMarks();
    editorMode = "edit";
    ui.duplicate.hidden = false;
    dirty = false;
    preflightReady = false;
    draftValidated = false;
    seedFieldTypes = {};
    inspectionTokens.seeds += 1;
    inspectionTokens.context += 1;
    clearLayerOptions("seeds");
    setSeedFieldOptions([], { preserve: false });
    clearLayerOptions("context");
    setContextFieldOptions([], { preserve: false });
    ui.form.reset();
    fieldValue("slug", project.slug);
    ui.form.elements.slug.disabled = true;
    fieldValue("name", project.name);
    fieldValue("description", project.description);
    fieldValue("source_path", project.source.path);
    fieldValue("source_layer", project.source.layer);
    fieldValue("source_crs", project.source.crs);

    const selection = project.selection || {};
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
    fieldValue("wms_url", project.imagery.service_url);
    fieldValue("wms_layer", project.imagery.layer);
    fieldValue("wms_version", project.imagery.version || "1.3.0");
    fieldValue("imagery_folders", (project.imagery.folders || []).join("\n"));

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
    const legacyParts = [];
    if (project.parcels?.enabled && !isExtentContext(selectedContextSource)) {
      legacyParts.push("una font d’agrupació o extensió");
    }
    byId("legacy-context-summary").hidden = !legacyParts.length;
    byId("legacy-context-description").textContent = legacyParts.length
      ? `Aquesta configuració encara usa ${legacyParts.join(" i ")} per agrupar llavors o definir l’extensió. La font neutral és independent.`
      : "";
    byId("preserve-legacy-context").checked = true;
    fieldValue(
      "building_source",
      project.buildings?.enabled && project.buildings?.collection_url
        ? "ogc_api_features"
        : "disabled",
    );
    fieldValue("building_url", project.buildings?.collection_url);
    fieldValue("building_filter", project.buildings?.filter);
    fieldValue("building_search_radius_m", project.buildings?.search_radius_m ?? 50);
    fieldValue("building_max_candidates", project.buildings?.max_candidates ?? 3);
    fieldValue("vocabulary_positive_labels", (project.vocabulary?.positive_labels || []).join("\n"));
    fieldValue("vocabulary_negative_labels", (project.vocabulary?.negative_labels || []).join("\n"));
    document.querySelectorAll("[data-evidence-model]").forEach((input) => {
      input.checked = (project.model_roles?.evidence || []).includes(input.dataset.evidenceModel);
    });
    document.querySelectorAll("[data-proposal-model]").forEach((input) => {
      input.checked = (project.model_roles?.proposal || []).includes(input.dataset.proposalModel);
    });
    setParameterValues(project);
    setOperators(project.run?.operators || (project.run?.operator ? [project.run.operator] : []));
    fieldValue("device", project.run?.device || "auto");
    fieldValue("visual_limit", project.run?.visual_limit ?? 50);
    fieldValue("prepare_only", project.run?.prepare_only);
    byId("editor-mode").textContent = "Configuració editable";
    byId("editor-title").textContent = project.name || project.slug;
    byId("editor-description").textContent = project.description || "Configuració completa de l’execució.";
    ui.preflightGrid.replaceChildren();
    renderExecutionEstimate(null);
    byId("seed-dataset-summary").textContent = "Explora un fitxer per descobrir capes i camps.";
    byId("context-dataset-summary").textContent = "La font es consulta dins del context de cada mostra més el buffer.";
    ui.message.textContent = "";
    setConditionalFields();
    updateChipDimensions();
    Object.keys(resourceControls).forEach(syncResourceSelection);
    updateEditorState();
    inspectConfiguredValue("seeds", project.source.path, project.source.layer);
    if (["local", "extent_local"].includes(selectedContextSource)) {
      inspectConfiguredValue(
        "context",
        selectedContextSource === "extent_local" ? project.parcels?.path : contextSource.path,
        configuredContextLayer,
      );
    }
  }

  function startNewProject() {
    clearValidationMarks();
    selectedSlug = null;
    editorMode = "create";
    ui.duplicate.hidden = true;
    dirty = true;
    preflightReady = false;
    draftValidated = false;
    seedFieldTypes = {};
    inspectionTokens.seeds += 1;
    inspectionTokens.context += 1;
    clearLayerOptions("seeds");
    setSeedFieldOptions([], { preserve: false });
    clearLayerOptions("context");
    setContextFieldOptions([], { preserve: false });
    ui.form.reset();
    setOperators([]);
    ui.form.elements.slug.disabled = false;
    setParameterValues(null);
    document.querySelectorAll("[data-proposal-model], [data-evidence-model]").forEach((input) => {
      input.checked = false;
    });
    byId("editor-mode").textContent = "Configuració nova";
    byId("editor-title").textContent = "Defineix una execució";
    byId("editor-description").textContent = "El slug serà l’identificador estable i el nom de la carpeta.";
    ui.preflightGrid.replaceChildren();
    renderExecutionEstimate(null);
    byId("seed-dataset-summary").textContent = "Explora un fitxer per descobrir capes i camps.";
    byId("context-dataset-summary").textContent = "La font es consulta dins del context de cada mostra més el buffer.";
    byId("legacy-context-summary").hidden = true;
    ui.message.textContent = "Desa la configuració abans de validar-la.";
    applyDefaultResources();
    setConditionalFields();
    updateChipDimensions();
    renderProjects();
    updateEditorState();
  }

  const preflightFieldNames = {
    seed_layer: ["source_path", "source_layer", "source_crs"],
    selection: [
      "selection_mode", "count", "source_fids", "selection_strategy",
      "stratify_by", "source_filters",
    ],
    imagery: [
      "imagery_type", "imagery_name", "imagery_provider", "imagery_product",
      "imagery_year", "imagery_crs", "imagery_attribution", "imagery_license",
      "resolution_m", "minimum_coverage", "wms_url", "wms_layer",
      "imagery_folders",
    ],
    geometric_context: [
      "context_source_type", "context_name", "context_buffer_m",
      "context_spatial_predicate", "context_path", "context_service_url",
      "context_layer", "context_id_attribute", "context_filter",
      "context_margin_m", "building_source", "building_url", "building_filter",
      "building_search_radius_m", "building_max_candidates",
    ],
    crops: [
      "context_size_m",
      "max_context_width_px", "max_context_height_px",
    ],
    vocabulary: ["vocabulary_positive_labels", "vocabulary_negative_labels"],
    device: ["device"],
  };

  function visibleControl(control) {
    return !control.closest("[hidden]");
  }

  function markInvalidControl(control, message) {
    if (!control || !visibleControl(control)) return;
    control.setAttribute("aria-invalid", "true");
    const container = control.closest(".field, .check-field, .model-config-card");
    if (!container) return;
    container.classList.add("validation-error");
    container.dataset.validationError = message;
    container.closest("details")?.setAttribute("open", "");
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

  function namedControls(name) {
    const value = ui.form.elements.namedItem(name);
    if (!value) return [];
    return value instanceof Element ? [value] : [...value];
  }

  function markClientValidationErrors() {
    clearValidationMarks();
    [...ui.form.elements].forEach((control) => {
      if (control instanceof Element && !control.checkValidity()) {
        markInvalidControl(control, control.validationMessage);
      }
    });
  }

  function markPreflightErrors(checks) {
    clearValidationMarks();
    checks.filter((check) => check.status === "error").forEach((check) => {
      if (check.name === "selection" && !ui.seedSelectionDialog.open) {
        ui.seedSelectionDialog.showModal();
      }
      (preflightFieldNames[check.name] || []).forEach((name) => {
        namedControls(name).forEach((control) => markInvalidControl(control, check.message));
      });
      if (check.name === "models") {
        ui.form.querySelectorAll("[data-model-parameter], [data-proposal-model], [data-evidence-model]")
          .forEach((control) => markInvalidControl(control, check.message));
      }
    });
  }

  function projectPayload() {
    markClientValidationErrors();
    const invalidSeedControl = [...ui.seedSelectionDialog.querySelectorAll("input, select, textarea")]
      .find((control) => !control.checkValidity());
    if (invalidSeedControl && !ui.seedSelectionDialog.open) {
      ui.seedSelectionDialog.showModal();
    }
    if (!ui.form.reportValidity()) throw new Error("Revisa els camps marcats amb un asterisc.");
    const data = new FormData(ui.form);
    const payload = Object.fromEntries(data.entries());
    payload.slug = editorMode === "edit" ? selectedSlug : String(payload.slug || "");
    try {
      payload.source_filters = payload.source_filters ? JSON.parse(payload.source_filters) : {};
    } catch (_error) {
      markInvalidControl(ui.form.elements.source_filters, "El JSON dels filtres no és vàlid");
      throw new Error("El JSON dels filtres no és vàlid.");
    }
    payload.source_fids = String(payload.source_fids || "").split(",").map((value) => value.trim()).filter(Boolean);
    payload.imagery_folders = lines(payload.imagery_folders);
    payload.automatic_review = false;
    payload.context_enabled = ["local", "wfs", "ogc_api_features"].includes(payload.context_source_type);
    payload.preserve_legacy_context = !byId("legacy-context-summary").hidden
      && byId("preserve-legacy-context").checked;
    payload.prepare_only = ui.form.elements.prepare_only.checked;
    payload.operators = [...runOperators];
    if (payload.selection_mode !== "count") {
      payload.selection_strategy = "source_order";
      payload.random_seed = 0;
    }
    if (payload.selection_strategy !== "random") {
      payload.stratify_by = "";
    }
    payload.proposal_models = [...document.querySelectorAll("[data-proposal-model]:checked")]
      .map((input) => input.dataset.proposalModel);
    if (!payload.proposal_models.length) {
      document.querySelectorAll("[data-proposal-model]").forEach((input) => {
        markInvalidControl(input, "Selecciona almenys un model de proposta");
      });
      throw new Error("Selecciona almenys un model de proposta.");
    }
    payload.models = [
      ...payload.proposal_models,
      ...[...document.querySelectorAll("[data-evidence-model]:checked")]
        .map((input) => input.dataset.evidenceModel),
    ];
    payload.vocabulary = {
      positive_labels: lines(payload.vocabulary_positive_labels),
      negative_labels: lines(payload.vocabulary_negative_labels),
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

  function resourceConfig(kind, { editor = false } = {}) {
    return Object.fromEntries(resourceFieldDefinitions[kind].flatMap((definition) => {
      const field = editor
        ? ui.resourceConfigEditor.querySelector(`[data-resource-config="${definition.name}"]`)
        : ui.form.elements[definition.name];
      if (!field) return [];
      if (definition.name === "imagery_folders") {
        const value = lines(field.value);
        return value.length ? [[definition.name, value]] : [];
      }
      const value = String(field.value || "").trim();
      if (!value) return [];
      return [[definition.name, definition.type === "number" ? Number(value) : value]];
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

  function slugify(value) {
    return String(value || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 64);
  }

  function renderResourceConfigEditor(kind) {
    const config = resourceConfig(kind);
    const defaults = {
      imagery_type: "wms",
      minimum_coverage: 0.99,
      wms_version: "1.3.0",
      context_source_type: "local",
      context_buffer_m: 10,
      context_spatial_predicate: "intersects",
      context_margin_m: 16,
    };
    ui.resourceConfigEditor.replaceChildren(...resourceFieldDefinitions[kind].map((definition) => {
      const label = document.createElement("label");
      label.className = `field${definition.wide ? " wide" : ""}`;
      const title = document.createElement("span");
      title.textContent = definition.label;
      let input;
      if (definition.type === "select") {
        input = document.createElement("select");
        const options = [
          { value: "", label: "Selecciona una opció" },
          ...(definition.options || []).map(([value, optionLabel]) => ({
            value, label: optionLabel,
          })),
        ];
        replaceOptions(input, options);
      } else if (definition.type === "textarea") {
        input = document.createElement("textarea");
        input.rows = 2;
      } else {
        input = document.createElement("input");
        input.type = definition.type || "text";
        if (definition.type === "number") input.step = "any";
        if (definition.min != null) input.min = definition.min;
        if (definition.max != null) input.max = definition.max;
      }
      input.dataset.resourceConfig = definition.name;
      input.required = Boolean(definition.required);
      const value = config[definition.name] ?? defaults[definition.name] ?? "";
      input.value = Array.isArray(value) ? value.join("\n") : value;
      label.append(title, input);
      if (definition.name === "imagery_folders") {
        const browse = document.createElement("button");
        browse.type = "button";
        browse.className = "button compact";
        browse.textContent = "Selecciona VRT / GeoTIFF / JP2";
        browse.addEventListener("click", () => openSpatialBrowser("imagery"));
        label.append(browse);
      }
      return label;
    }));
  }

  function validateResourceConfig(kind, config) {
    if (kind === "imagery_sources") {
      if (["mgrs_1k_wms", "coord_1k_wms", "wms"].includes(config.imagery_type) && (!config.wms_url || !config.wms_layer)) {
        throw new Error("Un recurs WMS requereix URL i capa WMS.");
      }
      if (config.imagery_type === "geotiff_collection" && !config.imagery_folders?.length) {
        throw new Error("Un recurs local requereix almenys un fitxer VRT/GeoTIFF/JP2 o una carpeta.");
      }
    }
    if (kind === "context_sources") {
      if (config.context_source_type === "local" && !config.context_path) {
        throw new Error("Un recurs d’entorn local requereix un fitxer vectorial.");
      }
      if (["wfs", "ogc_api_features", "extent_wfs"].includes(config.context_source_type)
        && !config.context_service_url) {
        throw new Error("Un recurs d’entorn remot requereix l’URL del servei.");
      }
    }
  }

  function showResourceDetails(kind) {
    const identifier = byId(resourceControls[kind].select).value;
    const stored = resourceEntries(kind).find((entry) => entry.id === identifier);
    const resource = stored || {
      label: identifier === "__disabled__" ? "Sense font d’entorn"
        : kind === "seed_sources" ? "Font de llavors pròpia"
        : segmentLogic.resourcePresentation(kind, resourceConfig(kind)).title,
      description: identifier === "__disabled__"
        ? "Aquesta configuració no consulta cap recurs d’entorn espacial."
        : "Configuració executable que no coincideix amb cap recurs actual del catàleg.",
      config: identifier === "__disabled__" ? { context_source_type: "disabled" } : resourceConfig(kind),
    };
    if (!identifier) return;
    byId("resource-detail-kind").textContent = resourceKindLabels[kind];
    byId("resource-detail-title").textContent = resource.label;
    byId("resource-detail-description").textContent = resource.description || "Sense descripció.";
    const labels = Object.fromEntries(
      resourceFieldDefinitions[kind].map((definition) => [definition.name, definition.label]),
    );
    ui.resourceDetailData.replaceChildren(...Object.entries(
      configuredResourceValues(kind, resource.config),
    ).map(([name, value]) => {
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = labels[name] || name.replaceAll("_", " ");
      detail.textContent = Array.isArray(value) ? value.join("\n") : String(value);
      row.append(term, detail);
      return row;
    }));
    byId("resource-detail-file").textContent = stored?.catalog_file
      ? `Fitxer del catàleg: ${stored.catalog_file}. L’eliminació es fa manualment en aquest YAML.`
      : "Aquesta font només està desada dins de la configuració.";
    ui.resourceDetailDialog.showModal();
  }

  function openResourceDialog(kind) {
    resourceKind = kind;
    ui.resourceForm.reset();
    renderResourceConfigEditor(kind);
    const seedPackage = kind === "seed_sources";
    byId("resource-dialog-title").textContent = seedPackage
      ? "Afig un paquet de llavors"
      : "Afig un recurs";
    byId("resource-dialog-description").textContent = seedPackage
      ? "El paquet s’afegirà al catàleg YAML i quedarà seleccionat en aquesta configuració. La mostra es configura per separat."
      : "El recurs s’afegirà al fitxer YAML corresponent i quedarà seleccionat en aquesta configuració.";
    byId("submit-resource").querySelector("span:last-child").textContent = seedPackage
      ? "Afig el paquet"
      : "Afig el recurs";
    const label = resourceLabel(kind);
    ui.resourceForm.elements.resource_label.value = label;
    ui.resourceForm.elements.resource_id.value = slugify(label);
    ui.resourceMessage.textContent = "";
    ui.resourceDialog.showModal();
  }

  function executionLabel(project) {
    const active = project.slug === selectedSlug ? activeJob() : jobs.find(
      (job) => job.project_slug === project.slug && ["queued", "running"].includes(job.state),
    );
    if (active) return active.state === "running" ? "Executant" : "En cua";
    const state = project.execution?.state;
    return {
      reviewable: "Revisable",
      prepared: "Preparat",
      stale: "Canvis pendents",
      invalid: "Resultat invàlid",
      incomplete: "Incomplet",
      completed: "Complet",
    }[state] || "Sense executar";
  }

  function renderProjects() {
    const values = [
      {
        value: "",
        label: editorMode === "create"
          ? "Configuració nova · sense desar"
          : "Selecciona una configuració",
      },
      ...catalog.projects.map((project) => ({
        value: project.slug,
        label: `${project.name || project.slug} · ${executionLabel(project)}`,
      })),
    ];
    replaceOptions(ui.projectSelect, values, editorMode === "create" ? "" : selectedSlug || "");
    updateTransferControls();
  }

  function updateTransferControls() {
    const link = byId("export-project");
    link.hidden = !selectedSlug || editorMode === "create";
    if (selectedSlug) {
      link.href = `/api/control/projects/${encodeURIComponent(selectedSlug)}/export`;
      link.download = `${selectedSlug}.salabret.zip`;
    }
    link.setAttribute("aria-disabled", String(dirty || Boolean(activeJob())));
  }

  function updateToolNavigation(project) {
    const execution = project?.execution;
    ui.openReview.href = execution?.review_url
      || (project ? `/review?project=${encodeURIComponent(project.slug)}` : "/review");
    ui.openAnalysis.href = execution?.metrics_url
      || (project ? `/analysis?project=${encodeURIComponent(project.slug)}` : "/analysis");
  }

  function fact(label, value, note = "", iconName = null) {
    const element = document.createElement("div");
    element.className = "project-fact";
    const title = document.createElement("span");
    if (iconName) {
      title.className = "field-heading-with-icon";
      title.append(iconElement(iconName), document.createTextNode(label));
    } else {
      title.textContent = label;
    }
    const content = document.createElement("b");
    content.textContent = value ?? "—";
    element.append(title, content);
    if (note) {
      const detail = document.createElement("small");
      detail.textContent = note;
      element.append(detail);
    }
    return element;
  }

  function elapsed(job) {
    const start = new Date(job.started_at || job.created_at).getTime();
    const end = job.finished_at ? new Date(job.finished_at).getTime() : Date.now();
    const seconds = Math.max(0, Math.floor((end - start) / 1000));
    return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  }

  function timestamp(value) {
    if (!value) return null;
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime())
      ? String(value)
      : parsed.toLocaleString("ca-ES", { dateStyle: "short", timeStyle: "medium" });
  }

  function duration(value) {
    if (value == null || !Number.isFinite(Number(value))) return null;
    const seconds = Number(value);
    if (seconds < 60) return `${seconds.toLocaleString("ca-ES", { maximumFractionDigits: 2 })} s`;
    const minutes = Math.floor(seconds / 60);
    const remainder = Math.round(seconds % 60);
    return `${minutes} min ${remainder} s`;
  }

  const runtimeLabels = {
    status: "Estat",
    device: "Dispositiu real",
    time_s: "Temps",
    reason: "Motiu",
    candidate_policy: "Política",
    model_name: "Model",
    raw_count: "Resultats bruts",
    detection_count: "Deteccions",
    proposal_count: "Propostes",
    group_count: "Grups",
    accepted_group_count: "Grups acceptats",
    accepted_proposal_count: "Propostes acceptades",
    consensus_count: "Consensos",
    native_mask_count: "Màscares natives",
    sam2_mask_count: "Màscares del segmentador",
    invalid_prompt_count: "Prompts no vàlids",
    mask_count: "Màscares",
    box_like_mask_count: "Màscares rectangulars",
    installation_candidate_count: "Instal·lacions candidates",
    deduplicated_mask_count: "Màscares deduplicades",
    global_installation_count: "Instal·lacions globals",
  };
  const runtimeStateLabels = {
    ok: "Correcte",
    skipped: "Omès",
    partial: "Parcial",
    failed: "Fallit",
  };

  function modelResultCard(name, metadata, { segmenter = false } = {}) {
    const card = document.createElement("article");
    card.className = `model-result-card${segmenter ? " segmenter" : ""}`;
    const header = document.createElement("header");
    const title = document.createElement("h3");
    const definition = catalog.models.find((model) => model.name === name);
    title.textContent = segmenter
      ? `Generació de màscares · ${metadata.model_name || "màscares natives / SAM2"}`
      : definition?.label || name;
    title.className = "heading-with-icon";
    const titleText = document.createElement("span");
    titleText.textContent = title.textContent;
    title.replaceChildren(iconElement("models"), titleText);
    const state = document.createElement("span");
    state.className = `job-state ${metadata.status || "configured"}`;
    state.textContent = runtimeStateLabels[metadata.status]
      || metadata.status
      || "Sense resultat";
    header.append(title, state);
    const details = document.createElement("dl");
    Object.entries(metadata).forEach(([key, value]) => {
      if (key === "status" || value == null || value === "") return;
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = runtimeLabels[key] || key.replaceAll("_", " ");
      detail.textContent = key === "time_s" ? duration(value) : String(value);
      row.append(term, detail);
      details.append(row);
    });
    card.append(header, details);
    return card;
  }

  function renderExecutionModels(execution) {
    if (!execution) {
      ui.executionModels.replaceChildren();
      return;
    }
    const modelNames = [...new Set([
      ...(execution.models || []),
      ...Object.keys(execution.model_results || {}),
    ])];
    const cards = modelNames.map((name) => modelResultCard(
      name,
      execution.model_results?.[name] || {},
    ));
    if (Object.keys(execution.segmenter || {}).length) {
      cards.push(modelResultCard("segmenter", execution.segmenter, { segmenter: true }));
    }
    ui.executionModels.replaceChildren(...cards);
  }

  function renderExecution() {
    const project = selectedProject();
    if (!project || editorMode === "create") {
      ui.executionPanel.hidden = true;
      ui.executionModels.replaceChildren();
      return;
    }
    ui.executionPanel.hidden = false;
    const job = latestJob();
    const active = activeJob();
    const execution = project.execution;
    const state = active?.state || execution?.state || job?.state || "configured";
    ui.executionState.className = `job-state ${state}`;
    ui.executionState.textContent = state;
    const cards = [];
    if (active) {
      cards.push(
        fact("Estat", active.message || active.stage, elapsed(active)),
        fact("Dispositiu", active.device, (active.operators || []).join(", ") || "operadors no indicats", "device"),
      );
    } else if (execution) {
      const hardware = execution.hardware || {};
      cards.push(
        fact("Llavors", execution.selection?.selected_seed_count, execution.selection?.strategy, "seeds"),
        fact("Mostres", execution.counts?.samples),
        fact("Màscares", execution.counts?.review_masks),
        fact("Instal·lacions", execution.counts?.installation_candidates),
      );
      if (execution.created_at) cards.push(fact("Creat", timestamp(execution.created_at)));
      if (execution.started_at) cards.push(fact("Inici", timestamp(execution.started_at)));
      if (execution.completed_at) cards.push(fact("Final", timestamp(execution.completed_at)));
      if (execution.duration_s != null) cards.push(fact("Durada total", duration(execution.duration_s)));
      if (execution.operators?.length) cards.push(fact("Operadors", execution.operators.join(", ")));
      if (execution.device) cards.push(fact("Dispositiu sol·licitat", execution.device, "", "device"));
      if (Object.keys(hardware).length) {
        if (hardware.system_ram_bytes != null) {
          cards.push(fact("RAM del sistema", segmentLogic.byteSize(hardware.system_ram_bytes)));
        }
        const cpuCounts = [
          hardware.physical_cpu_count == null ? null : `${hardware.physical_cpu_count} CPU físiques`,
          hardware.physical_core_count == null ? null : `${hardware.physical_core_count} nuclis físics`,
          hardware.logical_cpu_count == null ? null : `${hardware.logical_cpu_count} CPU lògiques`,
        ].filter(Boolean).join(" · ");
        if (hardware.cpu_model || hardware.processor || cpuCounts) {
          cards.push(fact("CPU", hardware.cpu_model || hardware.processor || hardware.machine, cpuCounts, "device"));
        }
        if (hardware.peak_process_memory_bytes != null) {
          cards.push(fact("Pic de memòria del procés", segmentLogic.byteSize(hardware.peak_process_memory_bytes)));
        }
        const gpus = hardware.gpus?.length
          ? hardware.gpus
          : hardware.cuda_device ? [{ name: hardware.cuda_device }] : [];
        gpus.forEach((gpu, index) => {
          const notes = [
            gpu.total_vram_bytes == null ? null : `${segmentLogic.byteSize(gpu.total_vram_bytes)} VRAM`,
            gpu.peak_memory_allocated_bytes == null ? null : `pic assignat ${segmentLogic.byteSize(gpu.peak_memory_allocated_bytes)}`,
            gpu.peak_memory_reserved_bytes == null ? null : `pic reservat ${segmentLogic.byteSize(gpu.peak_memory_reserved_bytes)}`,
          ].filter(Boolean).join(" · ");
          cards.push(fact(`GPU ${gpu.index ?? index}`, gpu.name || "GPU detectada", notes, "device"));
        });
        if (!gpus.length && hardware.cuda_available != null) {
          cards.push(fact("GPU CUDA", hardware.cuda_available ? "Disponible" : "No disponible"));
        }
        if (hardware.platform) cards.push(fact("Plataforma", hardware.platform, hardware.machine || ""));
      }
    } else {
      cards.push(fact("Estat", "Configurat", "Encara no s’ha executat"));
    }
    if (job?.error) cards.push(fact("Error", job.error));
    ui.executionSummary.replaceChildren(...cards);
    renderExecutionModels(execution);
    ui.executionActions.replaceChildren();
    ui.jobLog.hidden = expandedLogJobId !== job?.job_id;
    if (job) {
      const log = document.createElement("button");
      log.className = "button";
      log.type = "button";
      const expanded = expandedLogJobId === job.job_id;
      const toggle = segmentLogic.logToggleState(expanded);
      setIconLabel(log, "log", toggle.label);
      log.setAttribute("aria-controls", "job-log");
      log.setAttribute("aria-expanded", String(toggle.expanded));
      log.addEventListener("click", async () => {
        if (expandedLogJobId === job.job_id) {
          expandedLogJobId = null;
          renderExecution();
          return;
        }
        const payload = await request(`/api/control/jobs/${job.job_id}/log`);
        ui.jobLog.textContent = payload.log || "El procés encara no ha escrit cap línia al registre d’execució.";
        expandedLogJobId = job.job_id;
        renderExecution();
      });
      ui.executionActions.append(log);
    }
    if (active) {
      const cancel = document.createElement("button");
      cancel.className = "button danger";
      cancel.type = "button";
      setIconLabel(cancel, "close", "Cancel·la l’execució");
      cancel.addEventListener("click", async () => {
        await request(`/api/control/jobs/${active.job_id}/cancel`, { method: "POST" });
        await refreshData({ preserveForm: true });
      });
      ui.executionActions.append(cancel);
    } else if (execution?.review_url && execution?.metrics_url) {
      [["Obri la revisió", execution.review_url, "primary", "review"], ["Obri l’anàlisi", execution.metrics_url, "", "analysis"]]
        .forEach(([label, href, tone, iconName]) => {
          const link = document.createElement("a");
          link.className = `button ${tone}`.trim();
          link.href = href;
          setIconLabel(link, iconName, label);
          ui.executionActions.append(link);
        });
    }
  }

  function updateEditorState() {
    const project = selectedProject();
    ui.empty.hidden = true;
    ui.editor.hidden = false;
    ui.danger.hidden = editorMode === "create";
    const active = activeJob();
    updateTransferControls();
    const readOnly = editorMode === "edit"
      && segmentLogic.isReadOnlyExecution(project?.execution);
    ui.editor.classList.toggle("read-only", readOnly);
    ui.form.setAttribute("aria-readonly", String(readOnly));
    ui.form.querySelectorAll("input, select, textarea, button").forEach((control) => {
      if (control.id === "request-delete") return;
      control.disabled = Boolean(active) || readOnly;
    });
    Object.keys(resourceControls).forEach(updateResourceControl);
    if (!active && !readOnly) {
      byId("operator-remove").disabled = !runOperators.length;
    }
    if (editorMode === "edit") ui.form.elements.slug.disabled = true;
    ui.execute.disabled = Boolean(active)
      || readOnly
      || dirty
      || !preflightReady
      || editorMode === "create";
    byId("project-state").textContent = dirty
      ? "Esborrany no desat"
      : project ? executionLabel(project) : "Configuració nova";
    byId("project-state").classList.toggle("unsaved", dirty);
    if (readOnly) {
      byId("editor-mode").textContent = "Configuració en lectura";
      byId("editor-description").textContent = "Aquesta configuració ja ha produït un resultat immutable. Duplica-la per crear una variant executable.";
      if (!ui.message.textContent) {
        ui.message.textContent = "Execució finalitzada: la configuració i el resultat són de lectura; encara pots consultar-los, duplicar la configuració o eliminar-la.";
      }
    }
    updateToolNavigation(project);
    renderExecution();
  }

  async function selectProject(slug) {
    if (dirty && !window.confirm("Descartar els canvis no desats?")) {
      ui.projectSelect.value = selectedSlug || "";
      return false;
    }
    selectedSlug = slug;
    const project = selectedProject();
    if (!project) return false;
    populateProject(project);
    renderProjects();
    renderExecution();
    const url = new URL(window.location.href);
    url.searchParams.set("project", slug);
    window.history.replaceState(null, "", url);
    return true;
  }

  function renderPreflight(result, { draft = false } = {}) {
    ui.preflightGrid.replaceChildren(...result.checks.map((entry) => {
      const check = document.createElement("div");
      check.className = `check ${entry.status}`;
      const title = document.createElement("b");
      title.textContent = checkLabels[entry.name] || entry.name.replaceAll("_", " ");
      const message = document.createElement("span");
      message.textContent = entry.message;
      check.append(title, message);
      return check;
    }));
    renderExecutionEstimate(result.execution_estimate);
    preflightReady = !draft && result.ready;
    draftValidated = draft && result.ready;
    markPreflightErrors(result.checks);
    ui.message.textContent = result.ready
      ? draft
        ? `Esborrany vàlid: ${result.selected_seed_count} llavors. Desa’l per habilitar l’execució.`
        : `Configuració desada vàlida: ${result.selected_seed_count} llavors seleccionades.`
      : "L’execució està bloquejada. Resol les comprovacions en roig.";
    updateEditorState();
  }

  async function runPreflight() {
    if (!selectedSlug || dirty || segmentLogic.isReadOnlyExecution(selectedProject()?.execution)) return;
    ui.message.textContent = "Validant llavors, ortofoto, context, models i resultat…";
    try {
      const result = await request(`/api/control/projects/${encodeURIComponent(selectedSlug)}/preflight`, {
        method: "POST",
        body: "{}",
      });
      renderPreflight(result);
    } catch (error) {
      preflightReady = false;
      ui.message.textContent = error.message;
      updateEditorState();
    }
  }

  async function runDraftPreflight() {
    if (segmentLogic.isReadOnlyExecution(selectedProject()?.execution)) return;
    let payload;
    try {
      payload = projectPayload();
    } catch (error) {
      ui.message.textContent = `Configuració no vàlida: ${error.message}`;
      return;
    }
    ui.message.textContent = "Validant l’esborrany sense modificar la configuració desada…";
    try {
      const result = await request(
        editorMode === "create"
          ? "/api/control/project-drafts/preflight"
          : `/api/control/projects/${encodeURIComponent(selectedSlug)}/preflight-draft`,
        { method: "POST", body: JSON.stringify(payload) },
      );
      renderPreflight(result, { draft: true });
    } catch (error) {
      draftValidated = false;
      preflightReady = false;
      ui.message.textContent = error.message;
      updateEditorState();
    }
  }

  async function saveProject({ validate = false } = {}) {
    if (segmentLogic.isReadOnlyExecution(selectedProject()?.execution)) return false;
    let payload;
    try {
      payload = projectPayload();
    } catch (error) {
      ui.message.textContent = `Configuració no vàlida: ${error.message}`;
      return false;
    }
    ui.message.textContent = editorMode === "create" ? "Creant la configuració…" : "Desant els canvis…";
    const validateAfterSave = validate || draftValidated;
    try {
      const slug = editorMode === "create" ? payload.slug : selectedSlug;
      const project = await request(
        editorMode === "create"
          ? "/api/control/projects"
          : `/api/control/projects/${encodeURIComponent(selectedSlug)}`,
        { method: editorMode === "create" ? "POST" : "PUT", body: JSON.stringify(payload) },
      );
      selectedSlug = project.slug;
      editorMode = "edit";
      dirty = false;
      preflightReady = false;
      await refreshData({ selectSlug: project.slug });
      ui.message.textContent = "Configuració desada.";
      if (validateAfterSave) await runPreflight();
      return true;
    } catch (error) {
      ui.message.textContent = error.message;
      return false;
    }
  }

  function openDuplicateDialog() {
    const project = selectedProject();
    if (!project) return;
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
        `/api/control/projects/${encodeURIComponent(selectedSlug)}/clone`,
        { method: "POST", body: JSON.stringify(payload) },
      );
      ui.duplicateDialog.close();
      selectedSlug = project.slug;
      await refreshData({ selectSlug: project.slug });
      ui.message.textContent = "Variant creada a partir de la configuració desada.";
    } catch (error) {
      ui.duplicateMessage.textContent = error.message;
    }
  }

  async function executeProject() {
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
        body: JSON.stringify({ project_slug: selectedSlug }),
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
      && !segmentLogic.isReadOnlyExecution(selectedProject()?.execution)
    ) {
      dirty = true;
      preflightReady = false;
      draftValidated = false;
      renderExecutionEstimate(null);
      ui.message.textContent = "Hi ha canvis sense desar.";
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
    if (!modelControlsReady) renderModelControls();
    populateResourceSelectors();
    selectedSlug = segmentLogic.refreshedProjectSelection({
      selectionAtStart: previousSelectedSlug,
      currentSelection: selectedSlug,
      requestedSelection: selectSlug,
      projectSlugs: catalog.projects.map((project) => project.slug),
      creating: editorMode === "create",
    });
    renderProjects();
    if (selectedSlug && editorMode !== "create") {
      if (
        !preserveForm
        || (!selectionChangedDuringRefresh && selectedSlug !== previousSelectedSlug)
      ) {
        populateProject(selectedProject());
      }
      else updateEditorState();
    } else if (!selectedSlug && editorMode !== "create") {
      ui.editor.hidden = true;
      ui.empty.hidden = false;
      ui.danger.hidden = true;
      ui.executionPanel.hidden = true;
    }
    renderExecution();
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
      renderExecution();
      updateEditorState();
    } finally {
      jobsRefreshing = false;
    }
  }

  byId("export-project").addEventListener("click", (event) => {
    if (dirty || activeJob()) {
      event.preventDefault();
      byId("transfer-message").textContent = dirty
        ? "Desa els canvis abans d’exportar el projecte complet."
        : "Espera que acabe l’execució abans d’exportar el projecte.";
      return;
    }
    byId("transfer-message").textContent = "Preparant la descàrrega del projecte complet. Amb ortofotos i models pot tardar uns minuts; el navegador desarà el paquet quan estiga preparat.";
  });
  byId("import-project").addEventListener("click", () => {
    if (dirty) {
      byId("transfer-message").textContent = "Desa els canvis abans d’importar un projecte.";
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
    button.disabled = true;
    byId("cancel-import-project").disabled = true;
    byId("import-project-message").textContent = "Pujant i restaurant el projecte complet…";
    try {
      const response = await fetch("/api/control/projects/import", {
        method: "POST", headers: { "Content-Type": "application/zip" }, body: file,
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "No s’ha pogut importar el projecte.");
      editorMode = "edit";
      await refreshData({ selectSlug: payload.slug });
      byId("import-project-dialog").close();
      byId("transfer-message").textContent = `Projecte ${payload.slug} restaurat amb les dades, les cachés i les decisions de revisió.`;
    } catch (error) {
      byId("import-project-message").textContent = error.message;
    } finally {
      button.disabled = false;
      byId("cancel-import-project").disabled = false;
    }
  });

  byId("new-project").addEventListener("click", () => {
    if (dirty && !window.confirm("Descartar els canvis no desats?")) return;
    startNewProject();
  });
  ui.projectSelect.addEventListener("change", (event) => {
    const slug = event.target.value;
    if (slug) selectProject(slug);
    else event.target.value = selectedSlug || "";
  });
  Object.entries(resourceControls).forEach(([kind, control]) => {
    byId(control.detail).addEventListener("click", () => showResourceDetails(kind));
    byId(resourceControls[kind].select).addEventListener("change", () => {
      selectResource(kind);
    });
  });
  document.querySelectorAll("[data-add-resource]").forEach((button) => {
    button.addEventListener("click", () => openResourceDialog(button.dataset.addResource));
  });
  byId("close-resource-detail").addEventListener("click", () => ui.resourceDetailDialog.close());
  byId("cancel-resource").addEventListener("click", () => ui.resourceDialog.close());
  ui.resourceForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!resourceKind || !ui.resourceForm.reportValidity()) return;
    ui.resourceMessage.textContent = "Afegint el recurs…";
    try {
      const config = resourceConfig(resourceKind, { editor: true });
      validateResourceConfig(resourceKind, config);
      const payload = {
        id: ui.resourceForm.elements.resource_id.value,
        label: ui.resourceForm.elements.resource_label.value,
        description: ui.resourceForm.elements.resource_description.value,
        default: ui.resourceForm.elements.resource_default.checked,
        config,
      };
      const added = await request(
        `/api/control/resource-catalogs/${encodeURIComponent(resourceKind)}`,
        { method: "POST", body: JSON.stringify(payload) },
      );
      catalog = await request("/api/control/catalog");
      populateResourceSelectors();
      byId(resourceControls[resourceKind].select).value = added.id;
      applyResource(resourceKind, added.id);
      ui.resourceDialog.close();
      ui.message.textContent = `Recurs afegit a ${added.catalog_file}.`;
    } catch (error) {
      ui.resourceMessage.textContent = error.message;
    }
  });
  ui.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (ui.save.getAttribute("aria-busy") === "true") return;
    setBusy(ui.save, true);
    try {
      await saveProject();
    } finally {
      setBusy(ui.save, false);
    }
  });
  ui.form.addEventListener("input", (event) => {
    clearControlValidation(event.target);
    updateSeedSelectionSummary();
    updateExecutionPlanSummary();
    if (!event.target.matches("[data-transient]")) markDirty();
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
  ui.validate.addEventListener("click", async () => {
    if (ui.validate.getAttribute("aria-busy") === "true") return;
    setBusy(ui.validate, true);
    try {
      if (dirty) await runDraftPreflight();
      else await runPreflight();
    } finally {
      setBusy(ui.validate, false);
    }
  });
  ui.duplicate.addEventListener("click", openDuplicateDialog);
  byId("cancel-duplicate").addEventListener("click", () => ui.duplicateDialog.close());
  ui.duplicateForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await duplicateProject();
  });
  ui.execute.addEventListener("click", async () => {
    if (ui.execute.getAttribute("aria-busy") === "true") return;
    setBusy(ui.execute, true);
    try {
      await executeProject();
    } finally {
      setBusy(ui.execute, false);
    }
  });
  byId("operator-open").addEventListener("click", () => {
    ui.operatorForm.reset();
    ui.operatorError.textContent = "";
    ui.operatorDialog.showModal();
    ui.operatorName.focus();
  });
  byId("operator-cancel").addEventListener("click", () => ui.operatorDialog.close());
  ui.operatorForm.addEventListener("submit", (event) => {
    event.preventDefault();
    try {
      const operator = ui.operatorName.value.trim();
      runOperators = segmentLogic.normalizeOperators([...runOperators, operator]);
      renderOperators(operator);
      ui.operatorDialog.close();
      markDirty();
    } catch (error) {
      ui.operatorError.textContent = error.message;
    }
  });
  ui.operatorList.addEventListener("change", () => {
    byId("operator-remove").disabled = !ui.operatorList.value;
  });
  byId("operator-remove").addEventListener("click", () => {
    const selected = ui.operatorList.value;
    if (!selected) return;
    runOperators = runOperators.filter((operator) => operator !== selected);
    renderOperators();
    markDirty();
  });

  byId("browse-seeds").addEventListener("click", () => openSpatialBrowser("seeds"));
  byId("browse-context").addEventListener("click", () => openSpatialBrowser("context"));
  byId("close-spatial-dialog").addEventListener("click", () => ui.spatialDialog.close());
  byId("spatial-root").addEventListener("change", (event) => {
    browseSpatialDirectory(event.target.value, "");
  });
  byId("spatial-parent").addEventListener("click", () => {
    if (spatialLocation.parent != null) {
      browseSpatialDirectory(spatialLocation.rootId, spatialLocation.parent);
    }
  });
  byId("spatial-layer").addEventListener("change", renderSpatialLayer);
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
    ui.seedSelectionDialog.showModal();
  });
  byId("close-seed-selection").addEventListener("click", () => {
    ui.seedSelectionDialog.close();
  });
  byId("accept-seed-selection").addEventListener("click", () => {
    ui.seedSelectionDialog.close();
  });
  document.querySelectorAll("[data-seed-count]").forEach((button) => {
    button.addEventListener("click", () => {
      fieldValue("selection_mode", "count");
      fieldValue("count", button.dataset.seedCount);
      setConditionalFields();
      markDirty();
    });
  });
  byId("use-spatial-dataset").addEventListener("click", () => {
    if (spatialTarget === "imagery" && inspectedDataset?.raster) {
      const raster = inspectedDataset.raster;
      const values = { imagery_type: "geotiff_collection", imagery_folders: inspectedDataset.dataset.value,
        imagery_crs: raster.crs, resolution_m: raster.resolution_m };
      Object.entries(values).forEach(([name, value]) => {
        const input = ui.resourceConfigEditor.querySelector(`[data-resource-config="${name}"]`);
        if (input && value != null) input.value = value;
      });
      ui.spatialDialog.close();
      return;
    }
    const layer = selectedInspectedLayer();
    if (!inspectedDataset || !layer || !spatialTarget) return;
    inspectionTokens[spatialTarget] += 1;
    applyInspectedMetadata(spatialTarget, inspectedDataset, layer.name);
    ui.spatialDialog.close();
    markDirty();
  });
  byId("add-source-filter").addEventListener("click", () => {
    const attribute = byId("filter-attribute").value.trim();
    const type = seedFieldTypes[attribute] || "str";
    const boolean = type === "bool";
    const rawValue = (
      boolean ? byId("filter-boolean-value").value : byId("filter-value").value
    ).trim();
    if (!attribute || !rawValue) {
      ui.message.textContent = "Indica un camp i un valor per afegir el filtre.";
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
      markDirty();
      updateSeedSelectionSummary();
      updateExecutionPlanSummary();
    } catch (error) {
      ui.message.textContent = error.message;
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
      await refreshData();
    } catch (error) {
      byId("delete-message").textContent = error.message;
    }
  });

  loadSpatialCatalog().catch((error) => {
    ui.spatialMessage.textContent = error.message;
  });
  const requestedProject = new URLSearchParams(window.location.search).get("project");
  refreshData({ selectSlug: requestedProject }).catch((error) => {
    ui.empty.querySelector(".empty-state").textContent = error.message;
  });
  window.setInterval(() => refreshJobs().catch(() => {}), 3000);
})();
