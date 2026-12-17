(function exposeSegmentLogic(root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.SalabretSegmentLogic = api;
}(typeof globalThis === "object" ? globalThis : this, () => {
  "use strict";

  const normalizeGeometry = (value) => (
    String(value || "").trim().toLowerCase().replace(/^3d\s+/, "")
  );

  function selectableLayers(target, layers) {
    const geometric = (layers || []).filter((layer) => (
      layer.geometry && normalizeGeometry(layer.geometry) !== "none"
    ));
    if (target !== "seeds") return geometric;
    return geometric.filter((layer) => (
      ["point", "multipoint"].includes(normalizeGeometry(layer.geometry))
    ));
  }

  function layerSelection(target, layers, preferred = "") {
    const available = selectableLayers(target, layers);
    const selected = available.some((layer) => layer.name === preferred)
      ? preferred
      : (available[0] && available[0].name) || "";
    const placeholder = available.length
      ? target === "seeds" ? "Selecciona una capa de punts" : "Selecciona una capa geomètrica"
      : target === "seeds" ? "Sense capes de punts" : "Sense capes geomètriques";
    return {
      layer: available.find((layer) => layer.name === selected) || null,
      options: [
        { value: "", label: placeholder },
        ...available.map((layer) => ({
          value: layer.name,
          label: `${layer.name} · ${layer.geometry} · ${layer.crs || "CRS no declarat"}`,
        })),
      ],
      selected,
    };
  }

  function typedFieldOptions(fields, selected, placeholder) {
    const options = (fields || []).map((field) => ({
      value: field.name,
      label: `${field.name} · ${field.type}`,
    }));
    if (selected && !options.some((option) => option.value === selected)) {
      options.push({ value: selected, label: `${selected} · no trobat a la capa` });
    }
    return [{ value: "", label: placeholder }, ...options];
  }

  function resourceConfigMatches(current, expected, optionalWhenMissing = []) {
    const comparable = (value) => {
      if (Array.isArray(value)) return value.map((item) => String(item)).join("\n");
      return value == null ? "" : String(value).trim();
    };
    const optional = new Set(optionalWhenMissing);
    return Object.entries(expected || {}).every(([name, value]) => (
      (optional.has(name) && comparable(current && current[name]) === "")
      ||
      comparable(current && current[name]) === comparable(value)
    ));
  }

  function resourcePresentation(kind, config) {
    const value = (name) => config[name] == null || config[name] === ""
      ? "No indicat" : String(config[name]);
    if (kind === "imagery_sources") {
      const type = config.imagery_type;
      const title = [config.imagery_provider, config.imagery_product || config.imagery_name,
        config.imagery_year].filter(Boolean).join(" · ") || "Ortofoto sense metadades";
      return { title, rows: [
        ["Font", title],
        ["Accés", ({ mgrs_1k_wms: "WMS amb cache MGRS d’1 km",
          coord_1k_wms: "WMS amb cache COORD_1K", wms: "WMS directe",
          geotiff_collection: "Fitxers locals" })[type] || "No indicat"],
        ["Resolució", config.resolution_m == null || config.resolution_m === ""
          ? "No indicada" : `${config.resolution_m} m/px`],
        ["CRS", value("imagery_crs")],
        ...(type === "geotiff_collection"
          ? [["Fitxers o carpetes", (config.imagery_folders || []).join("\n") || "No indicats"]]
          : [["Capa", value("wms_layer")], ["Servei", value("wms_url")]]),
      ] };
    }
    const type = config.context_source_type || "disabled";
    if (type === "disabled") return {
      title: "Sense font d’entorn",
      rows: [["Font", "Cap capa d’entorn espacial seleccionada"]],
    };
    const local = ["local", "extent_local"].includes(type);
    const extent = ["extent_local", "extent_wfs"].includes(type);
    return { title: config.context_name || "Entorn espacial configurat", rows: [
      ["Font", config.context_name || "Nom no indicat"],
      ["Funció", extent ? "Agrupació de llavors i extensió d’anàlisi" : "Referència espacial"],
      ["Accés", local ? "Fitxer vectorial local" : type === "ogc_api_features" ? "OGC API Features" : "WFS"],
      [local ? "Fitxer" : "Servei", value(local ? "context_path" : "context_service_url")],
      ["Capa", value("context_layer")],
      ...(config.context_id_attribute ? [["Identificador", value("context_id_attribute")]] : []),
    ] };
  }

  function refreshedProjectSelection({
    selectionAtStart,
    currentSelection,
    requestedSelection = null,
    projectSlugs = [],
    creating = false,
  }) {
    if (creating) return null;
    const changedDuringRefresh = currentSelection !== selectionAtStart;
    const preferred = requestedSelection
      || (changedDuringRefresh ? currentSelection : selectionAtStart);
    return projectSlugs.includes(preferred) ? preferred : null;
  }

  function completedJobTransition(previousJobs, currentJobs) {
    const previousStates = new Map(
      previousJobs.map((job) => [job.job_id, job.state]),
    );
    return currentJobs.some((job) => (
      ["queued", "running"].includes(previousStates.get(job.job_id))
      && ["succeeded", "failed", "cancelled"].includes(job.state)
    ));
  }

  const terminalExecutionStates = new Set([
    "completed", "prepared", "reviewable", "stale",
  ]);

  function isReadOnlyExecution(execution) {
    return terminalExecutionStates.has(execution && execution.state);
  }

  function logToggleState(expanded) {
    return {
      expanded: Boolean(expanded),
      label: expanded
        ? "Oculta el registre d’execució"
        : "Mostra el registre d’execució",
    };
  }

  function estimateDuration(value) {
    const numeric = Number(value);
    if (!Number.isFinite(numeric) || numeric < 0) return null;
    let seconds = Math.round(numeric);
    const hours = Math.floor(seconds / 3600);
    seconds -= hours * 3600;
    const minutes = Math.floor(seconds / 60);
    seconds -= minutes * 60;
    return [
      hours ? `${hours} h` : null,
      minutes ? `${minutes} min` : null,
      seconds || (!hours && !minutes) ? `${seconds} s` : null,
    ].filter(Boolean).join(" ");
  }

  function executionEstimatePresentation(estimate = {}) {
    const comparableRuns = Number(estimate.comparable_run_count) || 0;
    const selectedSeeds = Number(estimate.selected_seed_count) || 0;
    const central = estimateDuration(estimate.estimated_duration_s);
    const range = estimate.estimated_duration_range_s || {};
    const minimum = estimateDuration(range.minimum);
    const maximum = estimateDuration(range.maximum);
    const hasHistoricalProjection = estimate.status === "available" && central;
    const history = hasHistoricalProjection
      ? {
        tone: "history",
        title: "Projecció total històrica",
        value: central,
        detail: [
          comparableRuns === 1
            ? "1 execució comparable"
            : `${comparableRuns} execucions comparables`,
          minimum && maximum ? `rang observat projectat: ${minimum} - ${maximum}` : null,
          selectedSeeds ? `${selectedSeeds.toLocaleString("ca-ES")} llavors seleccionades` : null,
        ].filter(Boolean).join(" · "),
      }
      : {
        tone: "unavailable",
        title: "Durada total no disponible",
        value: "Sense historial comparable",
        detail: "No hi ha execucions comparables per projectar el temps total d’aquesta selecció.",
      };

    const pacing = estimate.remote_pacing || {};
    const pacingDuration = pacing.status === "available"
      ? estimateDuration(pacing.maximum_base_pacing_s)
      : null;
    const serviceCount = (pacing.services || []).reduce(
      (total, service) => total + (Number(service.request_count_ceiling) || 0),
      0,
    );
    const remotePacing = pacingDuration
      ? {
        tone: "remote",
        title: "Pressupost màxim de pauses WFS",
        value: pacingDuration,
        detail: [
          "Cache freda i cap reutilització espacial: és un sostre de pauses base, no una estimació del temps total.",
          serviceCount ? `fins a ${serviceCount.toLocaleString("ca-ES")} peticions remotes` : null,
        ].filter(Boolean).join(" · "),
      }
      : null;
    return { history, remotePacing };
  }

  function normalizeOperators(values) {
    if (!Array.isArray(values)) throw new Error("Els operadors han de formar una llista.");
    const operators = values.map((value) => String(value).trim());
    if (operators.some((value) => !value)) {
      throw new Error("El nom de l’operador no pot estar buit.");
    }
    if (new Set(operators).size !== operators.length) {
      throw new Error("Aquest operador ja figura a la llista.");
    }
    return operators;
  }

  function byteSize(value) {
    const bytes = Number(value);
    if (!Number.isFinite(bytes) || bytes < 0) return "—";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let amount = bytes;
    let unit = 0;
    while (amount >= 1024 && unit < units.length - 1) {
      amount /= 1024;
      unit += 1;
    }
    return `${amount.toLocaleString("ca-ES", { maximumFractionDigits: amount < 10 ? 2 : 1 })} ${units[unit]}`;
  }

  function stripModelVocabulary(settings) {
    return Object.fromEntries(Object.entries(settings || {}).map(([model, value]) => [
      model,
      value && typeof value === "object" && !Array.isArray(value)
        ? Object.fromEntries(Object.entries(value).filter(([key]) => key !== "vocabulary"))
        : value,
    ]));
  }

  function roundHalfEven(value) {
    const lower = Math.floor(value);
    const fraction = value - lower;
    if (Math.abs(fraction - 0.5) < Number.EPSILON * Math.abs(value) * 2) {
      return lower % 2 === 0 ? lower : lower + 1;
    }
    return Math.round(value);
  }

  const compactNumber = (value) => Number(value).toLocaleString("ca-ES", {
    maximumFractionDigits: 2,
  });

  // Same minimum as preparation.effective_context_size, before adaptive parcel extents.
  function contextFootprint(minimum, resolution, profiles) {
    minimum = Number(minimum); resolution = Number(resolution);
    if (![minimum, resolution].every(v => Number.isFinite(v) && v > 0)) return null;
    const metres = Math.max(minimum, ...profiles.filter(p => p?.strategy === 'regular_grid').map(p => Number(p.size_m)));
    const pixels = roundHalfEven(metres / resolution);
    return Number.isSafeInteger(pixels) && pixels > 0 ? {metres, pixels, rgbBytes: pixels ** 2 * 3} : null;
  }

  function resizeDescription(nativeMin, nativeMax, target) {
    if (nativeMin === nativeMax && nativeMin === target) return "sense reescalat (×1)";
    if (target >= nativeMax) {
      const minimum = target / nativeMax;
      const maximum = target / nativeMin;
      const factor = Math.abs(maximum - minimum) < 0.005
        ? `×${compactNumber(maximum)}`
        : `×${compactNumber(minimum)}-${compactNumber(maximum)}`;
      return `ampliació ${factor}`;
    }
    if (target <= nativeMin) {
      const minimum = nativeMin / target;
      const maximum = nativeMax / target;
      const factor = Math.abs(maximum - minimum) < 0.005
        ? `×${compactNumber(maximum)}`
        : `×${compactNumber(minimum)}-${compactNumber(maximum)}`;
      return `reducció ${factor}`;
    }
    return `ampliació fins a ×${compactNumber(target / nativeMin)} o reducció fins a ×${compactNumber(nativeMax / target)}`;
  }

  function modelInputDescription(model, resolutionValue, parameters = {}) {
    const resolution = Number(resolutionValue);
    if (!Number.isFinite(resolution) || resolution <= 0) {
      return "Indica una resolució d’ortofoto vàlida per calcular els píxels natius.";
    }
    const crop = model.crop_profile || {};
    const preprocessing = model.input_preprocessing || {};
    let nativeMin;
    let nativeMax;
    let cropText;
    if (crop.strategy === "regular_grid") {
      nativeMin = Math.max(1, roundHalfEven(Number(crop.size_m) / resolution));
      nativeMax = nativeMin;
      cropText = `retall natiu ${compactNumber(crop.size_m)} m = ${nativeMin} × ${nativeMin} px, solapament ${compactNumber(crop.overlap_m)} m`;
    } else if (crop.strategy === "proposal_centered") {
      nativeMin = Math.max(1, Math.ceil(Number(crop.minimum_size_m) / resolution));
      nativeMax = Math.max(nativeMin, Math.ceil(Number(crop.maximum_size_m) / resolution));
      cropText = `retall natiu centrat en proposta ${nativeMin}-${nativeMax} px per costat (${compactNumber(crop.minimum_size_m)}-${compactNumber(crop.maximum_size_m)} m, marge ${compactNumber(crop.padding_m)} m; pot créixer per incloure propostes majors)`;
    } else {
      return `Font configurada: ${compactNumber(resolution)} m/px · perfil de retall no declarat.`;
    }
    let target;
    let inputText;
    if (preprocessing.mode === "fixed_square_resize") {
      target = Number(preprocessing.size_px);
      inputText = `${target} × ${target} px`;
    } else if (preprocessing.mode === "square_resize") {
      const configured = parameters[preprocessing.size_parameter];
      target = Number(configured != null
        ? configured
        : model.defaults && model.defaults[preprocessing.size_parameter]);
      inputText = `${target} × ${target} px`;
    } else if (preprocessing.mode === "short_long_resize") {
      const configuredShortest = parameters[preprocessing.shortest_edge_parameter];
      const configuredLongest = parameters[preprocessing.longest_edge_parameter];
      const shortest = Number(configuredShortest != null
        ? configuredShortest
        : model.defaults && model.defaults[preprocessing.shortest_edge_parameter]);
      const longest = Number(configuredLongest != null
        ? configuredLongest
        : model.defaults && model.defaults[preprocessing.longest_edge_parameter]);
      target = shortest;
      inputText = `${shortest} × ${shortest} px per al retall quadrat (costat llarg màxim ${longest} px)`;
    }
    if (!Number.isFinite(target) || target <= 0) {
      return `Font configurada: ${compactNumber(resolution)} m/px · ${cropText} · entrada no vàlida.`;
    }
    const resizeText = crop.strategy === "proposal_centered"
      ? `reescalat del rang configurat: ${resizeDescription(nativeMin, nativeMax, target)}; una proposta major recalcula el factor sobre el retall complet i pot requerir reducció`
      : resizeDescription(nativeMin, nativeMax, target);
    return `Font configurada: ${compactNumber(resolution)} m/px · ${cropText} · entrada del model ${inputText} · ${resizeText}.`;
  }

  const isExtentContext = (sourceType) => (
    ["extent_wfs", "extent_local", "cadastral_wfs", "cadastre_parcels"].includes(sourceType)
  );

  function contextControlVisible(classNames, sourceType) {
    const classes = new Set(Array.from(classNames || []));
    if (classes.has("context-source")) return true;
    if (sourceType === "disabled") return false;
    const extent = isExtentContext(sourceType);
    const local = ["local", "extent_local"].includes(sourceType);
    const remote = ["wfs", "ogc_api_features", "extent_wfs", "cadastral_wfs", "cadastre_parcels"].includes(sourceType);
    if (classes.has("context-local") && !local) return false;
    if (classes.has("context-remote") && !remote) return false;
    if (classes.has("context-ogc") && sourceType !== "ogc_api_features") return false;
    if (
      classes.has("context-layer")
      && !["local", "wfs"].includes(sourceType)
      && !extent
    ) return false;
    if (classes.has("context-extent") && !extent) return false;
    if (
      classes.has("context-neutral")
      && !["local", "wfs", "ogc_api_features"].includes(sourceType)
    ) return false;
    return true;
  }

  return {
    byteSize,
    roundHalfEven,
    contextFootprint,
    completedJobTransition,
    contextControlVisible,
    executionEstimatePresentation,
    isExtentContext,
    isReadOnlyExecution,
    layerSelection,
    logToggleState,
    modelInputDescription,
    normalizeOperators,
    normalizeGeometry,
    refreshedProjectSelection,
    resourceConfigMatches,
    resourcePresentation,
    selectableLayers,
    stripModelVocabulary,
    typedFieldOptions,
  };
}));
