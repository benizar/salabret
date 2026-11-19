(() => {
  "use strict";

  const map = L.map("map", {
    zoomControl: true,
    maxZoom: 24,
    boxZoom: false,
  }).setView([20, 0], 2);
  const overviewMap = L.map("overview-map", {
    zoomControl: false,
    attributionControl: false,
    maxZoom: 22,
    zoomSnap: 0,
    boxZoom: false,
  }).setView([20, 0], 1);
  map.createPane("originalSeeds");
  map.getPane("originalSeeds").style.zIndex = 690;
  overviewMap.createPane("originalSeeds");
  overviewMap.getPane("originalSeeds").style.zIndex = 690;
  map.createPane("reviewStatus");
  map.getPane("reviewStatus").style.zIndex = 675;

  const ui = Object.fromEntries([
    "project", "project-field", "project-label",
    "collection", "collection-field", "imagery", "counter",
    "reviewer", "reviewer-field", "reviewer-form", "reviewer-name",
    "reviewer-add", "reviewer-open", "reviewer-remove", "reviewer-dialog",
    "reviewer-cancel", "reviewer-error",
    "workbench-navigation", "execution-link", "review-link", "analysis-link",
    "state", "automatic-state",
    "details", "imagery-details",
    "message", "previous", "next", "accept", "remove", "undo", "edit",
    "draw", "edit-label", "draw-label", "work-tab", "metadata-tab",
    "work-panel", "metadata-panel", "status-filter", "model-filter", "grade-filter",
    "current-id", "fit-current", "fit-chips", "box-zoom",
    "split-view", "overview-scale",
    "previous-view", "busy", "goto-form", "goto-input", "goto-submit",
    "busy-label", "doubt", "doubt-dialog", "doubt-note", "doubt-description",
    "multi-select", "box-select", "selection-count",
    "edit-pencil-icon", "edit-save-icon",
    "remove-dialog", "remove-form", "remove-title", "remove-other-toggle",
    "remove-other-text", "remove-error", "remove-cancel",
    "proposal-section", "proposal-mode", "proposal-list", "export-reviewed",
    "toggle-mask-summary", "active-mask-summary", "active-mask-data",
  ].map((id) => [id, document.getElementById(id)]));
  if (window.location.pathname === "/review") {
    document.body.classList.add("workbench");
  }
  let workspaceGroups = [];
  let activeWorkspace = null;
  let collections = [];
  let reviewers = [];
  let activeReviewer = null;
  let workflowSummary = null;
  let geometryProposals = [];
  let ownEditedItemIds = new Set();
  let allItems = [];
  let items = [];
  let position = 0;
  let itemLayer = null;
  let collectionLayer = null;
  let overviewCollectionLayer = null;
  let wmsLayer = null;
  let overviewWmsLayer = null;
  let splitViewEnabled = false;
  let overviewZoomOffset = Math.log2(Number(ui["overview-scale"].value));
  let synchronizingViews = false;
  let mode = null;
  let busy = false;
  let busyTimer = null;
  let evidenceLayers = null;
  let evidenceRequest = 0;
  let consensusGradeById = null;
  let currentChipBounds = null;
  let viewHistory = [];
  let viewBeforeMove = null;
  let viewPreset = null;
  let applyingViewPreset = false;
  let restoringView = false;
  let historyReady = false;
  let chipColorById = new Map();
  let selectedItemIds = new Set();
  let multiSelectMode = false;
  let boxSelectButtonMode = false;
  let boxZoomMode = false;
  let shiftPressed = false;
  let boxSelecting = false;
  let boxOperation = null;
  let boxStart = null;
  let boxStartPoint = null;
  let boxSelectionLayer = null;
  let suppressSelectionClick = false;
  let editingLayers = [];
  let originalGeometryById = new Map();

  const chipColors = ["#0072B2", "#E69F00", "#009E73", "#CC79A7"];
  const originIcon = L.divIcon({
    className: "origin-star-marker",
    iconSize: [30, 30],
    iconAnchor: [15, 15],
    popupAnchor: [0, -15],
    html: [
      '<svg viewBox="0 0 24 24" aria-hidden="true">',
      '<path class="origin-star-halo" d="m12 1.7 3.15 6.38 7.04 1.02-5.1 4.97 1.2 7.01L12 17.77l-6.29 3.31 1.2-7.01-5.1-4.97 7.04-1.02L12 1.7Z"/>',
      '<path class="origin-star-shape" d="m12 1.7 3.15 6.38 7.04 1.02-5.1 4.97 1.2 7.01L12 17.77l-6.29 3.31 1.2-7.01-5.1-4.97 7.04-1.02L12 1.7Z"/>',
      "</svg>",
    ].join(""),
  });
  const reviewBadge = (className, path) => (
    `<svg class="review-badge ${className}" viewBox="0 0 24 24" aria-hidden="true">`
    + `<circle cx="12" cy="12" r="10"/><path d="${path}"/></svg>`
  );
  const reviewBadgePaths = {
    accepted: "m7 12 3 3 7-7",
    removed: "m8 8 8 8M16 8l-8 8",
    doubt: "M9.8 9a2.4 2.4 0 0 1 4.6.9c0 1.8-2.4 2.1-2.4 3.8M12 17.5h.01",
    pending: "M9.8 9a2.4 2.4 0 0 1 4.6.9c0 1.8-2.4 2.1-2.4 3.8M12 17.5h.01",
    waiting: "M12 7v5l3 2M7 4h10M7 20h10",
    adjudication: "M12 5v10M8 9l4-4 4 4M9 19h6",
    standby: "M8 12h8M12 8v8",
    edited: "M8.4 14.2 14.6 8l2.4 2.4-6.2 6.2-3.2.8.8-3.2Z",
    manual: "M12 7v10M7 12h10",
  };
  const reviewStatusLayer = L.layerGroup();
  const reviewDisplayGroup = L.layerGroup([reviewStatusLayer]).addTo(map);
  const geometryProposalLayer = L.geoJSON([], {
    style: (feature) => ({
      color: feature.properties?._proposal_state === "accepted" ? "#009E73" : "#7B5BA7",
      weight: 3,
      opacity: 0.9,
      dashArray: "7 5",
      fillColor: "#CC79A7",
      fillOpacity: 0.08,
    }),
  }).addTo(map);
  const layerLabel = (className, label) => (
    `<span class="layer-key ${className}"><i></i>${label}</span>`
  );

  const defaultEvidence = new Set([
    "origins", "spatial_context", "cadastral_parcels",
  ]);
  const sampleScopedEvidence = new Set([
    "origins", "spatial_context", "cadastral_parcels", "chip_bounds",
  ]);
  const evidenceGroups = Object.fromEntries([
    "origins", "spatial_context", "cadastral_parcels", "candidate_buildings",
    "chip_bounds", "detections", "proposal_masks", "consensus", "masks",
    "sample_installations", "installations",
  ].map((name) => {
    const group = L.layerGroup();
    if (defaultEvidence.has(name)) group.addTo(map);
    return [name, group];
  }));
  const overviewOriginsGroup = L.layerGroup();
  const layerControl = L.control.layers(null, {
    [layerLabel("key-review", "Màscares en revisió")]: reviewDisplayGroup,
    [layerLabel("key-context", "Propostes geomètriques")]: geometryProposalLayer,
    [layerLabel("key-origin", "Llavors originals")]: evidenceGroups.origins,
    [layerLabel("key-context", "Entorn espacial")]: evidenceGroups.spatial_context,
    [layerLabel("key-parcel", "Geometries d’agrupació/extensió")]: evidenceGroups.cadastral_parcels,
    [layerLabel("key-building", "Edificis candidats (referència)")]: evidenceGroups.candidate_buildings,
    [layerLabel("key-chips", "Límits dels xips (context)")]: evidenceGroups.chip_bounds,
    [layerLabel("key-detection", "Caixes de detecció")]: evidenceGroups.detections,
    [layerLabel("key-proposal", "Totes les màscares de proposta")]: evidenceGroups.proposal_masks,
    [layerLabel("key-consensus", "Caixes de consens")]: evidenceGroups.consensus,
    [layerLabel("key-mask", "Màscares finals")]: evidenceGroups.masks,
    [layerLabel("key-sample", "Instal·lacions de la mostra")]: evidenceGroups.sample_installations,
    [layerLabel("key-installation", "Instal·lacions originals")]: evidenceGroups.installations,
  }, { collapsed: true }).addTo(map);

  const current = () => items[position] || null;
  const workspaceId = () => activeWorkspace?.workspace_id || "";
  const workspaceApi = (path) => (
    `/api/workspaces/${encodeURIComponent(workspaceId())}${path}`
  );
  const collectionId = () => ui.collection.value;
  const currentCollection = () => collections.find(
    (entry) => entry.collection_id === collectionId(),
  );
  const managedReview = () => (
    currentCollection()?.review_policy !== "single"
  );
  const reviewerStorageKey = () => `salabret-reviewer:${workspaceId()}`;
  const metadata = (feature) => feature?.properties || {};
  const itemId = (feature) => metadata(feature)._review_item_id;
  const propertyList = (value) => (
    Array.isArray(value) ? value.map(String).join(", ") : value ? String(value) : ""
  );
  const modelLabels = {
    solarseg: "SolarSeg",
    agademer: "Agademer",
    deeppvmapper: "DeepPVMapper",
    owlv2: "OWLv2",
    owlv2_crop: "OWLv2",
    groundingdino: "GroundingDINO",
    groundingdino_crop: "GroundingDINO",
    yolo_world: "YOLO-World",
    yolo_world_crop: "YOLO-World",
    omdet: "OmDet",
    omdet_crop: "OmDet",
  };
  const normalizedReviewModel = (value) => String(value || "")
    .trim()
    .toLowerCase()
    .replace(/_crop$/, "");
  const reviewModelLabel = (value) => {
    const model = String(value || "").trim();
    return modelLabels[normalizedReviewModel(model)] || modelLabels[model] || model;
  };
  const propertyValues = (value) => (
    Array.isArray(value) ? value.map(String) : value ? [String(value)] : []
  );
  const modelList = (value) => [...new Map(propertyValues(value).map((model) => [
    normalizedReviewModel(model),
    reviewModelLabel(model),
  ])).values()].join(", ");
  const segmenterLabel = (value) => {
    if (!value) return "";
    if (value === "sam2") return "SAM2";
    if (value.endsWith("_native")) {
      const model = value.slice(0, -"_native".length);
      return `màscara nativa de ${modelLabels[model] || model}`;
    }
    return modelLabels[value] || value;
  };
  const detectionSummary = (properties) => {
    const promptModels = propertyValues(
      properties.proposal_models || properties.prompt_models,
    );
    const representativeModel = properties.representative_prompt_model
      || (promptModels.length === 1 ? promptModels[0] : "");
    const representativeSegmenter = properties.representative_segmenter
      || (propertyValues(properties.segmenters).length === 1
        ? propertyValues(properties.segmenters)[0]
        : "");
    const validatorModels = propertyValues(properties.validator_models);
    const qualityFlags = propertyValues(properties.segmentation_quality_flags);
    const geometryWarning = qualityFlags.some((flag) => (
      flag === "low_prompt_overlap" || flag === "mask_exceeds_prompt"
    ));
    return [
      representativeModel || representativeSegmenter
        ? [
          representativeModel ? modelList([representativeModel]) : "",
          representativeSegmenter === "sam2"
            ? "SAM2"
            : representativeSegmenter ? "màscara nativa" : "",
        ].filter(Boolean).join(" · ")
        : "",
      geometryWarning ? "geometria fora del prompt" : "",
      Number(properties.validator_rejected_count || 0) > 0
        ? `${modelList(validatorModels) || "Un validador"} discrepa`
        : "",
    ].filter(Boolean).join(" · ");
  };

  function legacyModelContributions(
    properties,
    maskFeatures = [],
    detectionFeatures = [],
  ) {
    const rows = new Map();
    const rowFor = (model) => {
      if (!rows.has(model)) {
        rows.set(model, {
          model,
          roles: new Set(),
          detection_ids: new Set(),
          labels: new Set(),
          scores: new Set(),
          mask_ids: new Set(),
          consensus_ids: new Set(),
          segmenters: new Set(),
          validator_accepted_count: 0,
          validator_rejected_count: 0,
          validator_positive_labels: new Set(),
          validator_negative_labels: new Set(),
        });
      }
      return rows.get(model);
    };
    const sourceMaskIds = new Set(propertyValues(properties.source_mask_ids));
    const sourceDetectionIds = new Set(
      propertyValues(properties.source_detection_ids),
    );
    const proposalModels = new Set(propertyValues(
      properties.proposal_models || properties.prompt_models,
    ));
    const sourceMasks = maskFeatures.filter((feature) => (
      sourceMaskIds.has(String(feature.properties?.mask_id || ""))
    ));
    sourceMasks.forEach((feature) => {
      const values = feature.properties || {};
      const model = values.proposal_model || values.prompt_model;
      if (!model) return;
      const row = rowFor(String(model));
      row.roles.add("proposal");
      if (values.mask_id) row.mask_ids.add(String(values.mask_id));
      if (values.consensus_id) row.consensus_ids.add(String(values.consensus_id));
      if (values.prompt_label) row.labels.add(String(values.prompt_label));
      if (values.prompt_score !== null && values.prompt_score !== undefined) {
        row.scores.add(Number(values.prompt_score));
      }
      if (values.segmenter) row.segmenters.add(String(values.segmenter));
    });
    detectionFeatures.forEach((feature) => {
      const values = feature.properties || {};
      const detectionId = String(values.detection_id || "");
      const validationSourceId = String(
        values.appearance_validation_source_detection_id || "",
      );
      if (!sourceDetectionIds.has(detectionId)
        && !sourceDetectionIds.has(validationSourceId)) return;
      const model = String(values.model || "");
      if (!model) return;
      const row = rowFor(model);
      row.detection_ids.add(detectionId);
      if (values.label) row.labels.add(String(values.label));
      if (values.score !== null && values.score !== undefined) {
        row.scores.add(Number(values.score));
      }
      const isValidator = values.appearance_validation_accepted !== null
        && values.appearance_validation_accepted !== undefined;
      row.roles.add(isValidator
        ? "validator"
        : proposalModels.has(model) ? "proposal" : "consensus_support");
      if (isValidator) {
        const accepted = values.appearance_validation_accepted === true
          || values.appearance_validation_accepted === 1
          || values.appearance_validation_accepted === "True";
        row[accepted
          ? "validator_accepted_count"
          : "validator_rejected_count"] += 1;
        if (values.appearance_validation_positive_label) {
          row.validator_positive_labels.add(
            String(values.appearance_validation_positive_label),
          );
        }
        if (values.appearance_validation_negative_label) {
          row.validator_negative_labels.add(
            String(values.appearance_validation_negative_label),
          );
        }
      }
    });
    propertyValues(properties.source_models).forEach((model) => {
      const row = rowFor(model);
      if (!proposalModels.has(model)) row.roles.add("consensus_support");
    });
    propertyValues(properties.validator_models).forEach((model) => {
      rowFor(model).roles.add("validator");
    });
    const representativeModel = properties.representative_prompt_model
      || (proposalModels.size === 1 ? [...proposalModels][0] : "");
    if (representativeModel) rowFor(representativeModel).roles.add(
      "representative_geometry",
    );
    const roleOrder = [
      "representative_geometry", "proposal", "consensus_support", "validator",
    ];
    return [...rows.values()].map((row) => ({
      ...row,
      roles: [...row.roles].sort(
        (first, second) => roleOrder.indexOf(first) - roleOrder.indexOf(second),
      ),
      detection_ids: [...row.detection_ids].sort(),
      labels: [...row.labels].sort(),
      scores: [...row.scores].filter(Number.isFinite).sort((a, b) => b - a),
      mask_ids: [...row.mask_ids].sort(),
      consensus_ids: [...row.consensus_ids].sort(),
      segmenters: [...row.segmenters].sort(),
      validator_positive_labels: [...row.validator_positive_labels].sort(),
      validator_negative_labels: [...row.validator_negative_labels].sort(),
    })).sort((first, second) => first.model.localeCompare(second.model));
  }

  const reviewModelContributions = (properties) => (
    Array.isArray(properties.model_contributions)
      ? properties.model_contributions
      : legacyModelContributions(properties)
  );
  const reviewModelLineage = (properties) => (
    window.SalabretReviewLogic.maskModelLineage(
      properties, reviewModelContributions(properties),
    )
  );

  function populateModelFilter(preferredModel = ui["model-filter"].value) {
    const models = new Map();
    let hasUnattributedMasks = false;
    allItems.forEach((item) => {
      const properties = metadata(item);
      const lineage = reviewModelLineage(properties);
      if (!lineage.length) hasUnattributedMasks = true;
      lineage.forEach((model) => {
        if (!models.has(model)) models.set(model, reviewModelLabel(model));
      });
    });
    const options = [
      ["all", "Tots els models"],
      ...[...models].sort((first, second) => (
        first[1].localeCompare(second[1], "ca", { sensitivity: "base" })
      )),
      ...(hasUnattributedMasks ? [["none", "Sense model"]] : []),
    ];
    ui["model-filter"].replaceChildren(...options.map(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      return option;
    }));
    ui["model-filter"].value = options.some(([value]) => value === preferredModel)
      ? preferredModel
      : "all";
  }

  function reviewMaskPopup(feature) {
    const properties = metadata(feature);
    const root = document.createElement("article");
    root.className = "review-mask-popup";
    const title = document.createElement("h3");
    title.textContent = properties._review_item_id || "Màscara";
    root.append(title);

    const geometry = document.createElement("section");
    geometry.className = "review-mask-popup-geometry";
    const geometryTitle = document.createElement("h4");
    geometryTitle.textContent = properties._review_geometry_edited
      ? "Origen de la geometria automàtica"
      : "Geometria representativa";
    const representativeModel = properties.representative_prompt_model;
    const geometryText = document.createElement("p");
    geometryText.textContent = representativeModel
      ? `${segmenterLabel(properties.representative_segmenter) || "Segmentador no registrat"} a partir de la proposta de ${modelList([representativeModel])}.`
      : "La procedència exacta del representant no està disponible en aquest paquet.";
    geometry.append(geometryTitle, geometryText);
    const geometryWarnings = propertyValues(
      properties.segmentation_quality_flags,
    );
    if (geometryWarnings.length) {
      const warning = document.createElement("small");
      warning.className = "review-mask-popup-provenance-warning";
      warning.textContent = "Avís: la màscara SAM2 ix massa de la caixa usada com a prompt.";
      geometry.append(warning);
    }
    root.append(geometry);

    const contributions = reviewModelContributions(properties);
    if (contributions.length) {
      const section = document.createElement("section");
      const heading = document.createElement("h4");
      heading.textContent = "Lectura per model";
      const rows = document.createElement("div");
      rows.className = "review-mask-popup-models";
      const roleLabels = {
        representative_geometry: "representant retingut",
        proposal: "proposta geomètrica",
        consensus_support: "suport de consens",
        validator: "validació",
      };
      contributions.forEach((contribution) => {
        const card = document.createElement("article");
        card.className = `review-mask-popup-model${
          contribution.roles?.includes("representative_geometry")
            ? " is-representative"
            : ""
        }`;
        const model = document.createElement("strong");
        model.textContent = modelLabels[contribution.model] || contribution.model;
        const roles = document.createElement("span");
        roles.className = "review-mask-popup-role";
        roles.textContent = propertyValues(contribution.roles)
          .map((role) => roleLabels[role] || role).join(" · ");
        const details = document.createElement("dl");
        const values = [
          ["Classe", propertyList(contribution.labels)],
          ["Score", propertyValues(contribution.scores)
            .map((score) => Number(score).toFixed(3)).join(", ")],
          ["Segmentació", propertyValues(contribution.segmenters)
            .map(segmenterLabel).join(", ")],
          ["Màscares", propertyList(contribution.mask_ids)],
          ["Validació", [
            Number(contribution.validator_accepted_count || 0)
              ? `${contribution.validator_accepted_count} positives`
              : "",
            Number(contribution.validator_rejected_count || 0)
              ? `${contribution.validator_rejected_count} negatives`
              : "",
            propertyList(contribution.validator_positive_labels),
            propertyList(contribution.validator_negative_labels),
          ].filter(Boolean).join(" · ")],
        ].filter(([, value]) => value);
        values.forEach(([label, value]) => {
          const term = document.createElement("dt");
          const description = document.createElement("dd");
          term.textContent = label;
          description.textContent = value;
          details.append(term, description);
        });
        card.append(model, roles, details);
        rows.append(card);
      });
      section.append(heading, rows);
      root.append(section);
    }

    const consensus = document.createElement("section");
    consensus.className = "review-mask-popup-consensus";
    const consensusTitle = document.createElement("h4");
    consensusTitle.textContent = "Consens automàtic";
    const consensusText = document.createElement("p");
    consensusText.textContent = [
      `Acord: ${automaticGradeLabel(properties.automatic_consensus_grade)}`,
      `Revisió: ${automaticGradeLabel(automaticReviewGrade(properties))}`,
      `${Number(properties.accepted_source_count || 0)} fonts acceptades`,
      `${Number(properties.rejected_source_count || 0)} fonts rebutjades`,
      modelList(properties.source_models),
    ].filter(Boolean).join(" · ");
    const note = document.createElement("small");
    note.textContent = Number(properties.source_mask_count || 0) > 1
      ? "La deduplicació conserva un representant; no uneix les geometries font."
      : "La geometria correspon a una única màscara font.";
    consensus.append(consensusTitle, consensusText, note);
    root.append(consensus);
    return root;
  }
  const selectedItems = () => items.filter(
    (item) => selectedItemIds.has(itemId(item)),
  );
  const selectionSize = () => selectedItems().length;
  const selectionLabel = () => (
    selectionSize() === 1 ? "1 seleccionada" : `${selectionSize()} seleccionades`
  );
  const boxSelectionEnabled = () => boxSelectButtonMode || shiftPressed;
  const boxInteractionEnabled = () => boxSelectionEnabled() || boxZoomMode;
  const actionableAssignment = (feature) => (
    !managedReview()
    || metadata(feature)._review_assignment_state === "assigned"
  );
  const resetSelection = () => {
    selectedItemIds = new Set(current() ? [itemId(current())] : []);
  };
  const sampleIdsFor = (feature) => {
    const properties = metadata(feature);
    return [...new Set([
      ...(Array.isArray(properties.source_sample_ids)
        ? properties.source_sample_ids
        : []),
      ...(properties.sample_id ? [properties.sample_id] : []),
      ...(Array.isArray(properties.source_chip_refs)
        ? properties.source_chip_refs.map((value) => String(value).split(":", 1)[0])
        : []),
    ].map(String))];
  };

  async function deriveMissingGrades(features) {
    const missing = features.filter((feature) => {
      const properties = metadata(feature);
      return !properties.automatic_consensus_grade
        && Array.isArray(properties.consensus_ids)
        && properties.consensus_ids.length;
    });
    if (!missing.length) return;
    if (consensusGradeById === null) {
      const document = await request(workspaceApi("/evidence/consensus"));
      consensusGradeById = new Map(
        (document.features || []).map((feature) => [
          feature.properties?.consensus_id,
          feature.properties?.automatic_consensus_grade,
        ]),
      );
    }
    missing.forEach((feature) => {
      const properties = metadata(feature);
      const grades = [...new Set(properties.consensus_ids
        .map((consensusId) => consensusGradeById.get(consensusId))
        .filter(Boolean))];
      properties.source_consensus_grades = grades.sort();
      properties.automatic_consensus_grade = grades.includes("red")
        ? "red"
        : grades.includes("orange")
        ? "orange"
        : grades.includes("green")
        ? "green"
        : null;
    });
  }
  const gradeColors = {
    green: "#2e7d32",
    orange: "#e69f00",
    red: "#c62828",
  };
  const automaticReviewGrade = (properties) => {
    if (properties.automatic_review_grade) {
      return properties.automatic_review_grade;
    }
    const hasQualityWarning = propertyValues(
      properties.segmentation_quality_flags,
    ).length > 0;
    if (properties.automatic_consensus_grade === "green" && (
      Number(properties.validator_rejected_count || 0) > 0
      || hasQualityWarning
    )) return "orange";
    return properties.automatic_consensus_grade;
  };
  const selectionColor = "#00C5FF";
  const humanReviewColors = {
    accepted: "#0072B2",
    removed: "#A7352A",
    doubt: "#6F4B8B",
  };
  const gradeColor = (properties, fallback) => (
    gradeColors[automaticReviewGrade(properties)] || fallback
  );
  const humanReviewStatus = (properties) => {
    if (properties._review_workflow_policy) {
      if (properties._review_assignment_state === "assigned") return "pending";
      return {
        include: "accepted",
        remove: "removed",
        uncertain: "doubt",
      }[properties._review_own_decision] || "pending";
    }
    return properties._review_decision === "remove"
      ? "removed"
      : properties.review_follow_up
      ? "doubt"
      : properties._review_state === "reviewed"
      ? "accepted"
      : "pending";
  };
  const humanReviewLabel = (properties) => {
    if (properties._review_workflow_policy) {
      if (properties._review_assignment_state === "assigned") {
        return "Pendent de la teua revisió";
      }
      return {
        include: "Acceptada per tu",
        remove: "Descartada per tu",
        uncertain: "Marcada com a dubte per tu",
      }[properties._review_own_decision] || "Sense tasca oberta per a tu";
    }
    return ({
      removed: "descartada",
      doubt: `pendent · dubte ${properties.review_follow_up}`,
      accepted: "acceptada",
      pending: "pendent",
    })[humanReviewStatus(properties)];
  };
  const automaticGradeLabel = (grade) => ({
    green: "Confiança alta",
    orange: "Confiança mitjana",
    red: "Confiança baixa",
  })[grade] || "Sense confiança";

  function updateAutomaticState(properties) {
    const grade = automaticReviewGrade(properties);
    ui["automatic-state"].textContent = [
      automaticGradeLabel(grade),
      detectionSummary(properties),
    ].filter(Boolean).join(" · ");
    ui["automatic-state"].className = `state${grade ? ` is-${grade}` : ""}`;
  }

  function normalizeLegacyAutomaticGrade(feature) {
    const properties = metadata(feature);
    if (
      properties.automatic_consensus_grade !== "red"
      || properties.automatic_acceptance_rule !== "owlv2_rejected"
    ) return;
    const positiveScore = Number(properties.validation_positive_score || 0);
    const minimumPositiveScore = Number(
      properties.validation_minimum_positive_score ?? 0.02,
    );
    if (positiveScore >= minimumPositiveScore) {
      properties.automatic_consensus_grade = "orange";
    }
  }

  function matchesFilters(item) {
    const properties = metadata(item);
    const status = ui["status-filter"].value;
    const model = ui["model-filter"].value;
    const grade = ui["grade-filter"].value;
    const ownDecision = properties._review_own_decision;
    const ownContribution = properties.review_contribution_reviewer_id
      === activeReviewer?.reviewer_id;
    const statusMatches = managedReview()
      ? status === "all"
        || (status === "pending" && properties._review_assignment_state === "assigned")
        || (status === "accepted" && ownDecision === "include")
        || (status === "removed" && ownDecision === "remove")
        || (status === "doubt" && ownDecision === "uncertain")
        || (status === "edited" && (
          ownEditedItemIds.has(properties._review_item_id)
          || (ownContribution && properties.review_contribution?.kind === "edit")
        ))
        || (status === "manual" && ownContribution
          && properties.review_contribution?.kind === "new")
      : status === "all"
      || (status === "pending" && properties._review_state === "pending")
      || (
        status === "accepted"
        && properties._review_state === "reviewed"
        && properties._review_decision === "include"
      )
      || (status === "removed" && properties._review_decision === "remove")
      || (status === "edited" && properties._review_geometry_edited === true)
      || (status === "manual" && properties._review_manually_created === true)
      || (status === "doubt" && Boolean(properties.review_follow_up));
    const automaticGrade = automaticReviewGrade(properties);
    const gradeMatches = grade === "all"
      || (grade === "none" && !automaticGrade)
      || automaticGrade === grade;
    const modelLineage = reviewModelLineage(properties);
    const modelMatches = model === "all"
      || (model === "none" && modelLineage.length === 0)
      || modelLineage.includes(model);
    return statusMatches && modelMatches && gradeMatches;
  }

  function applyFilters({
    preferredItemId = metadata(current())._review_item_id,
    fallbackPosition = position,
    moveMap = false,
  } = {}) {
    items = allItems.filter(matchesFilters);
    const preferredPosition = items.findIndex(
      (item) => metadata(item)._review_item_id === preferredItemId,
    );
    position = preferredPosition >= 0
      ? preferredPosition
      : items.length
      ? ((fallbackPosition % items.length) + items.length) % items.length
      : 0;
    const visibleIds = new Set(items.map(itemId));
    selectedItemIds = new Set(
      [...selectedItemIds].filter((selectedId) => visibleIds.has(selectedId)),
    );
    if (current()) selectedItemIds.add(itemId(current()));
    rebuildCollectionLayer();
    render({ moveMap: moveMap && preferredPosition < 0 });
  }

  function replaceItem(updated) {
    normalizeLegacyAutomaticGrade(updated);
    const itemId = metadata(updated)._review_item_id;
    const index = allItems.findIndex(
      (item) => metadata(item)._review_item_id === itemId,
    );
    if (index >= 0) allItems[index] = updated;
  }

  function reviewItemStyle(feature) {
    const properties = metadata(feature);
    const active = properties._review_item_id === itemId(current());
    const selected = selectedItemIds.has(properties._review_item_id);
    const grade = gradeColor(properties, "#7A817D");
    const color = selected ? selectionColor : grade;
    return {
      color,
      weight: active ? 5 : selected ? 3.5 : 1.8,
      opacity: selected ? 1 : 0.78,
      dashArray: null,
      fillColor: color,
      fillOpacity: selected ? 0 : 0.14,
      className: active
        ? "review-mask review-mask-active review-mask-selected"
        : selected
        ? "review-mask review-mask-selected"
        : "review-mask",
    };
  }

  function selectItem(index, { additive = false } = {}) {
    const selected = items[index];
    if (!selected) return;
    const selectedId = itemId(selected);
    if (!additive) {
      selectedItemIds = new Set([selectedId]);
      position = index;
    } else if (selectedItemIds.has(selectedId)) {
      if (selectedItemIds.size === 1) return;
      selectedItemIds.delete(selectedId);
      if (itemId(current()) === selectedId) {
        position = items.findIndex((item) => selectedItemIds.has(itemId(item)));
      }
    } else {
      selectedItemIds.add(selectedId);
      position = index;
    }
    render();
  }

  function rebuildOverviewCollectionLayer() {
    if (overviewCollectionLayer) overviewMap.removeLayer(overviewCollectionLayer);
    overviewCollectionLayer = L.geoJSON(
      { type: "FeatureCollection", features: items },
      {
        style: (feature) => {
          const style = reviewItemStyle(feature);
          return {
            ...style,
            weight: selectedItemIds.has(itemId(feature)) ? 3 : 1.5,
            fillOpacity: selectedItemIds.has(itemId(feature)) ? 0 : 0.10,
          };
        },
        onEachFeature: (feature, layer) => {
          layer.on("click", (event) => {
            L.DomEvent.stopPropagation(event);
            if (mode !== null) return;
            const index = items.findIndex(
              (item) => itemId(item) === itemId(feature),
            );
            if (index >= 0) {
              selectItem(index);
              map.panTo(layer.getBounds().getCenter(), { animate: false });
            }
          });
        },
      },
    );
    if (map.hasLayer(reviewDisplayGroup)) {
      overviewCollectionLayer.addTo(overviewMap);
    }
  }

  function rebuildCollectionLayer() {
    if (collectionLayer) reviewDisplayGroup.removeLayer(collectionLayer);
    collectionLayer = L.geoJSON(
      { type: "FeatureCollection", features: items },
      {
        style: reviewItemStyle,
        onEachFeature: (feature, layer) => {
          layer.on("click", (event) => {
            L.DomEvent.stopPropagation(event);
            if (suppressSelectionClick) return;
            const selected = items.findIndex(
              (item) => metadata(item)._review_item_id === metadata(feature)._review_item_id,
            );
            if (selected >= 0 && mode === null) {
              selectItem(selected, {
                additive: multiSelectMode
                  || event.originalEvent.ctrlKey
                  || event.originalEvent.metaKey,
              });
            }
          });
          layer.bindPopup(() => reviewMaskPopup(feature), {
            className: "review-mask-popup-shell",
            maxWidth: 480,
            minWidth: 320,
          });
        },
      },
    ).addTo(reviewDisplayGroup);
    reviewStatusLayer.clearLayers();
    collectionLayer.eachLayer((layer) => {
      const properties = metadata(layer.feature);
      const reviewStatus = humanReviewStatus(properties);
      const badgeShape = properties._review_manually_created === true
        ? "manual"
        : properties._review_geometry_edited === true
        ? "edited"
        : reviewStatus;
      const badge = reviewBadge(
        `review-status-${reviewStatus}`,
        reviewBadgePaths[badgeShape],
      );
      const icon = L.divIcon({
        className: "review-status-marker",
        iconSize: [24, 24],
        iconAnchor: [12, 12],
        html: badge,
      });
      L.marker(
        layer.getCenter?.() || layer.getBounds().getCenter(),
        {
          icon,
          pane: "reviewStatus",
          interactive: false,
          keyboard: false,
        },
      ).addTo(reviewStatusLayer);
    });
    rebuildOverviewCollectionLayer();
  }

  function focusCurrentLayer() {
    itemLayer = null;
    if (!collectionLayer) return;
    collectionLayer.setStyle(reviewItemStyle);
    overviewCollectionLayer?.setStyle((feature) => {
      const style = reviewItemStyle(feature);
      return {
        ...style,
        weight: selectedItemIds.has(itemId(feature)) ? 3 : 1.5,
        fillOpacity: selectedItemIds.has(itemId(feature)) ? 0 : 0.10,
      };
    });
    const selectedLayers = [];
    collectionLayer.eachLayer((layer) => {
      const layerItemId = itemId(layer.feature);
      const selected = selectedItemIds.has(layerItemId);
      const active = layerItemId === itemId(current());
      layer.getElement()?.classList.toggle("review-mask-selected", selected);
      layer.getElement()?.classList.toggle("review-mask-active", active);
      if (selected) selectedLayers.push(layer);
      if (active) {
        itemLayer = layer;
      }
    });
    selectedLayers.forEach((layer) => layer.bringToFront());
    if (itemLayer) {
      itemLayer.bringToFront();
    }
  }

  async function request(url, options = {}) {
    const response = await fetch(url, {
      headers: {
        "Content-Type": "application/json",
        ...(activeReviewer
          ? { "X-Reviewer-ID": activeReviewer.reviewer_id }
          : {}),
        ...(options.headers || {}),
      },
      ...options,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      throw new Error(error.detail || response.statusText);
    }
    return response.json();
  }

  function configureStatusFilter() {
    const previous = ui["status-filter"].value;
    const options = managedReview()
      ? [
        ["pending", "Per revisar"],
        ["accepted", "Acceptades per mi"],
        ["removed", "Descartades per mi"],
        ["doubt", "Marcades com a dubte"],
        ["edited", "Amb edició proposada"],
        ["manual", "Màscares noves proposades"],
        ["all", "Tota la meua revisió"],
      ]
      : [
        ["all", "Totes"], ["pending", "Pendents"],
        ["accepted", "Acceptades"], ["removed", "Descartades"],
        ["edited", "Editades"], ["manual", "Creades manualment"],
        ["doubt", "Amb dubtes"],
      ];
    ui["status-filter"].replaceChildren(...options.map(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      return option;
    }));
    ui["status-filter"].value = options.some(([value]) => value === previous)
      ? previous
      : options[0][0];
  }

  function populateReviewers(preferredReviewerId = null) {
    const selectedId = preferredReviewerId
      || activeReviewer?.reviewer_id
      || window.localStorage.getItem(reviewerStorageKey())
      || "";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Selecciona el teu nom";
    ui.reviewer.replaceChildren(placeholder, ...reviewers.map((reviewer) => {
      const option = document.createElement("option");
      option.value = reviewer.reviewer_id;
      option.textContent = reviewer.display_name;
      return option;
    }));
    if (reviewers.some((reviewer) => reviewer.reviewer_id === selectedId)) {
      ui.reviewer.value = selectedId;
    }
    activeReviewer = reviewers.find(
      (reviewer) => reviewer.reviewer_id === ui.reviewer.value,
    ) || null;
    ui["reviewer-field"].hidden = false;
    ui["reviewer-remove"].disabled = !activeReviewer;
  }

  async function loadReviewers(preferredReviewerId = null) {
    reviewers = await request(workspaceApi("/reviewers"));
    populateReviewers(preferredReviewerId);
  }

  function visibleGeometryProposals() {
    const status = ui["status-filter"].value;
    return geometryProposals.filter((feature) => (
      status === "edited"
        ? feature.properties?._proposal_kind === "edit"
        : status === "manual"
        ? feature.properties?._proposal_kind === "new"
        : true
    ));
  }

  function renderGeometryProposals() {
    const visibleProposals = visibleGeometryProposals();
    ui["proposal-section"].hidden = !managedReview()
      || !activeReviewer
      || visibleProposals.length === 0;
    ui["proposal-mode"].textContent = "Edicions i màscares noves que has proposat durant la teua revisió.";
    const stateLabels = {
      submitted: "Pendent",
      accepted: "Acceptada",
      rejected: "Rebutjada",
      superseded: "Substituïda",
    };
    ui["proposal-list"].replaceChildren(...visibleProposals.map((feature) => {
      const properties = feature.properties || {};
      const card = document.createElement("article");
      card.className = "proposal-card";
      const title = document.createElement("strong");
      title.textContent = properties._proposal_kind === "new"
        ? "Màscara nova"
        : `Edició de ${properties._proposal_source_item_id || "màscara"}`;
      const state = document.createElement("span");
      state.className = `proposal-state ${properties._proposal_state || "submitted"}`;
      state.textContent = stateLabels[properties._proposal_state] || properties._proposal_state;
      const actions = document.createElement("div");
      actions.className = "proposal-card-actions";
      const focus = document.createElement("button");
      focus.type = "button";
      focus.dataset.proposalAction = "focus";
      focus.dataset.proposalId = String(feature.id);
      focus.textContent = "Mostra al mapa";
      actions.append(focus);
      card.append(title, state, actions);
      return card;
    }));
    geometryProposalLayer.clearLayers();
    if (visibleProposals.length) {
      geometryProposalLayer.addData({
        type: "FeatureCollection",
        features: visibleProposals,
      });
    }
  }

  async function loadGeometryProposals() {
    if (!managedReview() || !activeReviewer || !collectionId()) {
      geometryProposals = [];
      ownEditedItemIds = new Set();
      geometryProposalLayer.clearLayers();
      ui["proposal-section"].hidden = true;
      return;
    }
    const query = new URLSearchParams({ mine: "true" });
    const document = await request(workspaceApi(
      `/collections/${encodeURIComponent(collectionId())}/geometry-proposals?${query}`,
    ));
    geometryProposals = document.features || [];
    ownEditedItemIds = new Set(
      geometryProposals
        .filter((proposal) => proposal.properties?._proposal_kind === "edit")
        .map((proposal) => proposal.properties?._proposal_source_item_id),
    );
    renderGeometryProposals();
  }

  async function loadWorkflowSummary() {
    if (!collectionId()) return;
    workflowSummary = await request(workspaceApi(
      `/collections/${encodeURIComponent(collectionId())}/workflow`,
    ));
    const collection = currentCollection();
    if (collection) collection.review_policy = workflowSummary.policy;
    configureStatusFilter();
    await loadGeometryProposals();
  }

  function setMessage(value = "") {
    ui.message.textContent = value;
  }

  function setBusy(active, label = "Desant al GeoPackage…") {
    if (busyTimer) window.clearTimeout(busyTimer);
    busy = active;
    document.body.setAttribute("aria-busy", String(active));
    ui.busy.classList.toggle("saved", !active);
    ui["busy-label"].textContent = active ? label : "Canvis desats";
    ui.busy.hidden = false;
    if (!active) {
      busyTimer = window.setTimeout(() => {
        ui.busy.hidden = true;
      }, 1200);
    }
    updateButtons();
  }

  function hideBusy() {
    busy = false;
    ui.busy.hidden = true;
    document.body.setAttribute("aria-busy", "false");
    updateButtons();
  }

  function viewSnapshot() {
    const center = map.getCenter();
    return { lat: center.lat, lng: center.lng, zoom: map.getZoom() };
  }

  function sameView(first, second) {
    return first && second
      && Math.abs(first.lat - second.lat) < 1e-10
      && Math.abs(first.lng - second.lng) < 1e-10
      && first.zoom === second.zoom;
  }

  function pushView(view) {
    if (!view || sameView(viewHistory[viewHistory.length - 1], view)) return;
    viewHistory.push(view);
    if (viewHistory.length > 30) viewHistory.shift();
    updateButtons();
  }

  map.on("movestart", () => {
    if (!applyingViewPreset && viewPreset !== null) {
      viewPreset = null;
      updateButtons();
    }
    if (historyReady && !restoringView) viewBeforeMove = viewSnapshot();
  });
  map.on("moveend", () => {
    if (restoringView) {
      restoringView = false;
    } else if (historyReady && viewBeforeMove && !sameView(viewBeforeMove, viewSnapshot())) {
      pushView(viewBeforeMove);
    }
    viewBeforeMove = null;
  });

  function syncOverviewFromDetail() {
    if (!splitViewEnabled || synchronizingViews) return;
    synchronizingViews = true;
    overviewMap.setView(
      map.getCenter(),
      Math.max(overviewMap.getMinZoom(), map.getZoom() - overviewZoomOffset),
      { animate: false },
    );
    synchronizingViews = false;
  }

  map.on("moveend", syncOverviewFromDetail);
  overviewMap.on("moveend", () => {
    if (!splitViewEnabled || synchronizingViews) return;
    synchronizingViews = true;
    map.setView(
      overviewMap.getCenter(),
      Math.min(map.getMaxZoom(), overviewMap.getZoom() + overviewZoomOffset),
      { animate: false },
    );
    synchronizingViews = false;
  });

  function configureWms() {
    if (wmsLayer) {
      layerControl.removeLayer(wmsLayer);
      map.removeLayer(wmsLayer);
    }
    if (overviewWmsLayer) overviewMap.removeLayer(overviewWmsLayer);
    wmsLayer = null;
    overviewWmsLayer = null;
    const selected = currentCollection();
    const descriptor = selected?.wms;
    const url = descriptor?.url || descriptor?.service_url;
    const layers = descriptor?.layers || descriptor?.layer;
    const provider = descriptor?.provider || "";
    const dateOrEdition = descriptor?.date || descriptor?.year
      || descriptor?.edition || "No indicada";
    const product = descriptor?.product || layers || "Imatgeria de referència";
    ui.imagery.textContent = url && layers
      ? [provider, product, dateOrEdition].filter(Boolean).join(" · ")
      : "Imatgeria de referència no configurada";
    ui.imagery.title = url || "";
    const imageryValues = {
      Proveïdor: provider || "No indicat",
      Producte: product,
      "Data / edició": dateOrEdition,
      Capa: layers || "No configurada",
      Servei: url || "No configurat",
      Atribució: descriptor?.attribution || "No indicada",
      Llicència: descriptor?.license || "No indicada",
    };
    ui["imagery-details"].replaceChildren();
    Object.entries(imageryValues).forEach(([label, value]) => {
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = label;
      description.textContent = String(value);
      ui["imagery-details"].append(term, description);
    });
    if (url && layers) {
      const options = {
        layers,
        format: descriptor.format || "image/jpeg",
        transparent: descriptor.transparent === true,
        version: descriptor.version || "1.1.1",
        attribution: descriptor.attribution || "",
        maxZoom: Number(descriptor.maxZoom || 24),
        updateWhenIdle: true,
        updateWhenZooming: false,
        updateInterval: 1000,
        keepBuffer: 0,
        ...(descriptor.options || {}),
      };
      wmsLayer = L.tileLayer.wms(url, options).addTo(map);
      overviewWmsLayer = L.tileLayer.wms(url, options);
      if (splitViewEnabled) overviewWmsLayer.addTo(overviewMap);
      wmsLayer.setZIndex(0);
      wmsLayer.bringToBack();
      layerControl.addOverlay(
        wmsLayer,
        layerLabel("key-imagery", `Imatgeria de referència · ${dateOrEdition}`),
      );
    }
  }

  map.on("overlayadd", (event) => {
    if (
      splitViewEnabled
      && event.layer === wmsLayer
      && overviewWmsLayer
      && !overviewMap.hasLayer(overviewWmsLayer)
    ) {
      overviewWmsLayer.addTo(overviewMap);
    }
    if (
      event.layer === reviewDisplayGroup
      && overviewCollectionLayer
      && !overviewMap.hasLayer(overviewCollectionLayer)
    ) {
      overviewCollectionLayer.addTo(overviewMap);
    }
    if (
      splitViewEnabled
      && event.layer === evidenceGroups.origins
      && !overviewMap.hasLayer(overviewOriginsGroup)
    ) {
      overviewOriginsGroup.addTo(overviewMap);
    }
  });
  map.on("overlayremove", (event) => {
    if (event.layer === wmsLayer && overviewWmsLayer) {
      overviewMap.removeLayer(overviewWmsLayer);
    }
    if (event.layer === reviewDisplayGroup && overviewCollectionLayer) {
      overviewMap.removeLayer(overviewCollectionLayer);
    }
    if (event.layer === evidenceGroups.origins) {
      overviewMap.removeLayer(overviewOriginsGroup);
    }
  });

  function evidenceStyle(layer, feature) {
    const properties = feature.properties || {};
    const chipColor = chipColors[
      (chipColorById.get(properties.chip_id) || 0) % chipColors.length
    ];
    const styles = {
      cadastral_parcels: {
        color: "#d09a00", weight: 3, dashArray: "10 5",
        fillColor: "#f2c94c", fillOpacity: 0.08, className: "evidence-parcel",
      },
      candidate_buildings: {
        color: "#fffdf7", weight: 2.4, dashArray: "4 3",
        fillColor: "#3b3024", fillOpacity: 0.12, className: "evidence-building",
      },
      spatial_context: {
        color: "#6b5ca5", weight: 2.5, dashArray: "6 4",
        fillColor: "#8c7bc0", fillOpacity: 0.10, className: "evidence-context",
      },
      chip_bounds: {
        color: chipColor, weight: 2.4, dashArray: "8 5",
        fillColor: chipColor, fillOpacity: 0.14, opacity: 1,
        className: "evidence-chip",
      },
      detections: {
        color: gradeColor(properties, "#dc7b24"),
        weight: 2.4,
        fillOpacity: properties.automatic_consensus_grade ? 0.12 : 0.02,
        className: "evidence-vector",
      },
      consensus: {
        color: gradeColor(properties, "#315eaa"),
        weight: 2.4,
        dashArray: "7 4",
        fillOpacity: properties.automatic_consensus_grade ? 0.16 : 0.03,
        className: "evidence-vector",
      },
      masks: {
        color: gradeColor(properties, "#087f8c"), weight: 2.5,
        fillOpacity: 0.20, className: "evidence-vector",
      },
      sample_installations: {
        color: "#704e9b", weight: 2.5, fillOpacity: 0.10,
        className: "evidence-vector",
      },
      installations: {
        color: "#f5f2e9", weight: 2.5, dashArray: "3 3",
        fillColor: "#303b44", fillOpacity: 0.10,
        className: "evidence-installation",
      },
    };
    if (layer === "proposal_masks") {
      const status = properties.validation_status;
      return {
        color: gradeColor(
          properties,
          status === "accepted" ? "#2d8a57" : status === "rejected" ? "#b2483d" : "#8b6f27",
        ),
        weight: 2.5,
        fillOpacity: 0.14,
        className: "evidence-vector",
      };
    }
    return styles[layer] || { color: "#59636b", weight: 1, fillOpacity: 0.05 };
  }

  function evidenceLabel(layer, feature) {
    const properties = feature.properties || {};
    return [
      layer,
      properties.model,
      properties.label,
      properties.validation_status,
      properties.detection_id || properties.mask_id || properties.consensus_id
        || properties.context_id || properties.building_id
        || properties.installation_id,
    ].filter(Boolean).join(" · ");
  }

  function chipLabel(feature) {
    return String(feature.properties?.chip_id || "xip")
      .replace(/^chip-/i, "")
      .toUpperCase()
      .replaceAll("-", " ");
  }

  function evidencePopup(feature) {
    const list = document.createElement("dl");
    Object.entries(feature.properties || {}).forEach(([key, value]) => {
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = key;
      description.textContent = value === null ? "" : String(value);
      list.append(term, description);
    });
    return list;
  }

  function enrichReviewModelEvidence(item, documents) {
    const properties = metadata(item);
    const hasModelContributions = Array.isArray(
      properties.model_contributions,
    );
    const maskFeatures = documents.find(([layer]) => layer === "masks")
      ?.[1]?.features || [];
    const detectionFeatures = documents.find(([layer]) => layer === "detections")
      ?.[1]?.features || [];
    const representative = maskFeatures.find((feature) => (
      String(feature.properties?.mask_id || "")
        === String(properties.representative_mask_id || "")
    ));
    if (representative) {
      const values = representative.properties || {};
      properties.representative_consensus_id ||= values.consensus_id || null;
      properties.representative_prompt_model ||=
        values.proposal_model || values.prompt_model || null;
      properties.representative_prompt_label ||= values.prompt_label || null;
      properties.representative_prompt_score ??= values.prompt_score ?? null;
      properties.representative_segmenter ||= values.segmenter || null;
      properties.representative_prompt_overlap_fraction ??=
        values.prompt_overlap_fraction ?? null;
      properties.representative_mask_to_prompt_area_ratio ??=
        values.mask_to_prompt_area_ratio ?? null;
      if (!Array.isArray(properties.segmentation_quality_flags)) {
        const flags = [];
        if (
          properties.representative_segmenter === "sam2"
          && Number(properties.representative_prompt_overlap_fraction) < 0.75
        ) flags.push("low_prompt_overlap");
        if (
          properties.representative_segmenter === "sam2"
          && Number(properties.representative_mask_to_prompt_area_ratio) > 1.25
        ) flags.push("mask_exceeds_prompt");
        properties.segmentation_quality_flags = flags;
      }
    }
    if (!hasModelContributions) {
      properties.model_contributions = legacyModelContributions(
        properties,
        maskFeatures,
        detectionFeatures,
      );
    }
  }

  function renderMaskSummary() {
    const item = current();
    ui["active-mask-data"].replaceChildren();
    const properties = metadata(item);
    const generators = reviewModelLineage(properties);
    const score = properties.representative_prompt_score;
    const area = properties.area_m2;
    const values = item ? {
      "Model de màscara": properties._review_manually_created
        ? "Creació manual" : modelList(generators) || "No registrat",
      Segmentació: properties._review_manually_created ? "Dibuix manual"
        : segmenterLabel(properties.representative_segmenter)
          || propertyValues(properties.segmenters).map(segmenterLabel).join(", ")
          || "No registrada",
      Àrea: area != null && Number.isFinite(Number(area))
        ? `${Number(area).toLocaleString("ca", { maximumFractionDigits: 2 })} m²` : "No registrada",
      "Score proposta": score != null && Number.isFinite(Number(score))
        ? Number(score).toLocaleString("ca", { maximumFractionDigits: 3 }) : "No registrat",
      Confiança: automaticGradeLabel(automaticReviewGrade(properties)),
      Revisió: humanReviewLabel(properties),
      ID: properties._review_item_id,
    } : { Estat: "Selecciona una màscara" };
    Object.entries(values).forEach(([label, value]) => {
      const row = document.createElement("tr");
      const heading = document.createElement("th");
      const cell = document.createElement("td");
      heading.scope = "row";
      heading.textContent = label;
      cell.textContent = value;
      row.append(heading, cell);
      ui["active-mask-data"].append(row);
    });
  }

  function renderMetadataDetails(properties) {
    ui.details.replaceChildren();
    const evidenceValues = Object.fromEntries(
      Object.entries(properties).filter(([key]) => (
        !key.startsWith("_review_") && key !== "model_contributions"
      )),
    );
    const detailValues = {
      ID: properties._review_item_id,
      Source: properties._review_source_id || "manual",
      Version: properties._review_version,
      Reason: properties._review_removal_reason || "",
      ...(properties._review_workflow_policy ? {
        Revisor: properties._review_reviewer_name,
        Ronda: properties._review_round_no,
        "Estat de la teua tasca": humanReviewLabel(properties),
        "La teua decisió": properties._review_own_decision || "",
      } : {}),
      ...evidenceValues,
    };
    Object.entries(detailValues).forEach(([label, value]) => {
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = label;
      description.textContent = window.SalabretReviewLogic.metadataValue(value);
      ui.details.append(term, description);
    });
  }

  async function loadEvidence(item, { fitChips = false } = {}) {
    const requestId = ++evidenceRequest;
    currentChipBounds = null;
    chipColorById = new Map();
    Object.values(evidenceGroups).forEach((group) => group.clearLayers());
    overviewOriginsGroup.clearLayers();
    if (!item) return;
    if (evidenceLayers === null) {
      evidenceLayers = await request(workspaceApi("/evidence/layers"));
      const availableLayers = new Set(evidenceLayers);
      Object.entries(evidenceGroups).forEach(([layer, group]) => {
        if (availableLayers.has(layer)) return;
        layerControl.removeLayer(group);
        map.removeLayer(group);
      });
    }
    const itemBounds = L.geoJSON(item).getBounds();
    const bounds = itemBounds.pad(1.2);
    const query = new URLSearchParams({
      minx: bounds.getWest(), miny: bounds.getSouth(),
      maxx: bounds.getEast(), maxy: bounds.getNorth(),
    });
    const sampleIds = sampleIdsFor(item);
    const sampleQuery = new URLSearchParams(
      sampleIds.map((sampleId) => ["sample_id", sampleId]),
    );
    const documents = await Promise.all(evidenceLayers.map(async (layer) => [
      layer,
      await request(
        sampleScopedEvidence.has(layer) && sampleIds.length
          ? workspaceApi(`/evidence/${encodeURIComponent(layer)}?${sampleQuery}`)
          : workspaceApi(`/evidence/${encodeURIComponent(layer)}?${query}`),
      ),
    ]));
    if (requestId !== evidenceRequest) return;
    const previousLineage = reviewModelLineage(metadata(item)).join(",");
    enrichReviewModelEvidence(item, documents);
    if (previousLineage !== reviewModelLineage(metadata(item)).join(",")) {
      populateModelFilter();
      if (!matchesFilters(item)) {
        applyFilters({ moveMap: true });
        return;
      }
    }
    collectionLayer?.eachLayer((layer) => {
      if (itemId(layer.feature) === itemId(item)) {
        layer.setStyle?.(reviewItemStyle(layer.feature));
        if (layer.isPopupOpen?.()) {
          layer.setPopupContent(reviewMaskPopup(layer.feature));
        }
      }
    });
    if (itemId(current()) === itemId(item)) {
      updateAutomaticState(metadata(item));
      renderMaskSummary();
      renderMetadataDetails(metadata(item));
    }
    const chipDocument = documents.find(([layer]) => layer === "chip_bounds")?.[1];
    chipColorById = new Map(
      [...new Set((chipDocument?.features || []).map(
        (feature) => feature.properties?.chip_id,
      ).filter(Boolean))]
        .sort()
        .map((chipId, index) => [chipId, index]),
    );
    let chipBounds = null;
    documents.forEach(([layer, document]) => {
      (document.features || []).forEach(normalizeLegacyAutomaticGrade);
      const vectors = L.geoJSON(document, {
        style: (feature) => evidenceStyle(layer, feature),
        pointToLayer: (feature, latlng) => layer === "origins"
          ? L.marker(latlng, { icon: originIcon, pane: "originalSeeds" })
          : L.circleMarker(latlng, {
            radius: 6, color: "#171c19", weight: 2,
            fillColor: "#FFD400", fillOpacity: 0.95,
          }),
        onEachFeature: (feature, vectorLayer) => {
          const label = evidenceLabel(layer, feature);
          if (layer === "chip_bounds") {
            const colorIndex = (
              chipColorById.get(feature.properties?.chip_id) || 0
            ) % chipColors.length;
            vectorLayer.bindTooltip(chipLabel(feature), {
              permanent: true,
              direction: "center",
              className: `chip-map-label chip-map-label-${colorIndex}`,
              opacity: 1,
            });
          } else if (label) {
            vectorLayer.bindTooltip(label, { className: "evidence-hover-label" });
          }
          vectorLayer.bindPopup(evidencePopup(feature), { maxWidth: 420 });
        },
      }).addTo(evidenceGroups[layer]);
      if (layer === "origins") {
        L.geoJSON(document, {
          pointToLayer: (_feature, latlng) => L.marker(latlng, {
            icon: originIcon,
            pane: "originalSeeds",
          }),
        }).addTo(overviewOriginsGroup);
      }
      if (layer === "chip_bounds" && vectors.getLayers().length) {
        chipBounds = vectors.getBounds();
      }
    });
    if (splitViewEnabled && map.hasLayer(evidenceGroups.origins)) {
      overviewOriginsGroup.addTo(overviewMap);
    }
    focusCurrentLayer();
    if (chipBounds?.isValid()) {
      currentChipBounds = chipBounds;
      if (fitChips) {
        map.fitBounds(chipBounds.pad(0.06), { maxZoom: 22, animate: false });
        historyReady = true;
      }
    } else if (fitChips && itemBounds.isValid()) {
      map.fitBounds(itemBounds.pad(2.5), { maxZoom: 22, animate: false });
      historyReady = true;
    }
  }

  function render({ moveMap = false, fitChips = false } = {}) {
    const item = current();
    renderMaskSummary();
    const pending = items.filter(
      (entry) => managedReview()
        ? metadata(entry)._review_assignment_state === "assigned"
        : metadata(entry)._review_state === "pending",
    ).length;
    ui["selection-count"].textContent = selectionLabel();
    ui.counter.textContent = item
      ? `${position + 1} / ${items.length} · ${pending} pendents`
      : visibleGeometryProposals().length
      ? "Propostes pròpies"
      : "Sense elements";
    if (!item) {
      ui.state.textContent = visibleGeometryProposals().length
        ? "Consulta les teues propostes geomètriques"
        : "No hi ha elements per revisar";
      ui.state.className = "state";
      ui["automatic-state"].textContent = visibleGeometryProposals().length
        ? "Selecciona Mostra al mapa per localitzar una proposta"
        : "No hi ha elements per revisar";
      ui["automatic-state"].className = "state";
      ui["current-id"].textContent = "Cap màscara seleccionada";
      ui["selection-count"].textContent = "0 seleccionades";
      ui.details.replaceChildren();
      focusCurrentLayer();
      updateButtons();
      loadEvidence(null);
      return;
    }
    focusCurrentLayer();
    const properties = metadata(item);
    const reviewStatus = humanReviewStatus(properties);
    ui["current-id"].textContent = properties._review_item_id;
    ui["current-id"].title = properties._review_item_id;
    const humanLabel = humanReviewLabel(properties);
    ui.state.textContent = humanLabel.charAt(0).toUpperCase() + humanLabel.slice(1);
    ui.state.className = `state${
      reviewStatus === "removed"
        ? " is-removed"
        : reviewStatus === "accepted"
        ? " is-accepted"
        : reviewStatus === "doubt"
        ? " is-doubt"
       : reviewStatus === "pending"
         ? " is-pending"
        : reviewStatus === "waiting"
        ? " is-waiting"
        : reviewStatus === "adjudication"
        ? " is-adjudication"
        : reviewStatus === "standby"
        ? " is-pending"
         : ""
    }`;
    updateAutomaticState(properties);
    renderMetadataDetails(properties);
    const bounds = L.geoJSON(item).getBounds();
    if (moveMap && bounds.isValid()) {
      map.panTo(bounds.getCenter(), { animate: false });
    }
    loadEvidence(item, { fitChips }).catch((error) => setMessage(error.message));
    updateButtons();
  }

  function updateButtons() {
    const item = current();
    const selectedCount = selectionSize();
    const disabled = !item || selectedCount === 0 || mode !== null || busy;
    const proposalTriage = currentCollection()?.purpose === "proposal_triage";
    [ui.previous, ui.next].forEach((button) => {
      button.disabled = disabled;
    });
    const assignmentDisabled = disabled || selectedItems().some(
      (selected) => !actionableAssignment(selected),
    );
    [ui.accept, ui.remove].forEach((button) => {
      button.disabled = assignmentDisabled;
    });
    ui.doubt.disabled = assignmentDisabled || (managedReview() && selectedItems().some(
      (selected) => metadata(selected)._review_assignment_role === "adjudicator",
    ));
    ui.undo.disabled = managedReview() || disabled || selectedItems().some(
      (selected) => metadata(selected)._review_can_undo !== true,
    );
    ui.edit.disabled = busy
      || proposalTriage
      || (managedReview() && !activeReviewer)
      || !item
      || selectedCount === 0
      || mode === "draw";
    ui.draw.disabled = busy || proposalTriage
      || (managedReview() && !activeReviewer)
      || !collectionId() || mode === "edit";
    ui["multi-select"].disabled = busy || mode !== null;
    ui["box-select"].disabled = busy || mode !== null;
    ui["box-zoom"].disabled = busy || mode !== null;
    ui["split-view"].disabled = busy;
    ui["goto-input"].disabled = busy || mode !== null;
    ui["goto-submit"].disabled = busy || mode !== null;
    ui["multi-select"].setAttribute("aria-pressed", String(multiSelectMode));
    ui["box-select"].setAttribute("aria-pressed", String(boxSelectionEnabled()));
    ui["fit-current"].disabled = busy || !item || mode !== null;
    ui["fit-chips"].disabled = busy || !item || mode !== null;
    ui["fit-current"].setAttribute("aria-pressed", String(viewPreset === "current"));
    ui["fit-chips"].setAttribute("aria-pressed", String(viewPreset === "chips"));
    ui["box-zoom"].setAttribute("aria-pressed", String(boxZoomMode));
    ui["split-view"].setAttribute("aria-pressed", String(splitViewEnabled));
    ui["previous-view"].disabled = busy || viewHistory.length === 0 || mode !== null;
    ui.project.disabled = busy || mode !== null;
    ui.collection.disabled = busy || mode !== null;
    ui["export-reviewed"].disabled = busy || mode !== null
      || !workspaceId() || !collectionId();
    ui.reviewer.disabled = busy || mode !== null;
    ui["reviewer-name"].disabled = busy || mode !== null;
    ui["reviewer-add"].disabled = busy || mode !== null;
    ui["reviewer-open"].disabled = busy || mode !== null;
    ui["reviewer-remove"].disabled = busy || mode !== null
      || !activeReviewer;
    ui["status-filter"].disabled = busy || mode !== null;
    ui["model-filter"].disabled = busy || mode !== null;
    ui["grade-filter"].disabled = busy || mode !== null;
    [ui["work-tab"], ui["metadata-tab"]].forEach((tab) => {
      tab.disabled = busy || mode !== null;
    });
    ui["edit-label"].textContent = mode === "edit"
      ? managedReview() ? "Envia proposta" : "Desa canvis"
      : managedReview() ? "Proposa edició" : "Edita";
    ui["edit-pencil-icon"].hidden = mode === "edit";
    ui["edit-save-icon"].hidden = mode !== "edit";
    ui["draw-label"].textContent = mode === "draw"
      ? "Cancel·la"
      : managedReview() ? "Proposa nova" : "Crea nova";
    syncSelectionToolState();
  }

  async function loadItems(
    preferredItemId = null,
    { fitChips = preferredItemId === null, resetHistory = preferredItemId === null } = {},
  ) {
    setMessage();
    if (managedReview() && !activeReviewer) {
      allItems = [];
      items = [];
      position = 0;
      selectedItemIds.clear();
      populateModelFilter();
      rebuildCollectionLayer();
      render();
      setMessage("Selecciona el teu nom per carregar la teua cua de revisió.");
      return;
    }
    const document = await request(
      workspaceApi(
        `/collections/${encodeURIComponent(collectionId())}/${
          managedReview() ? "review-queue" : "items"
        }`,
      ),
    );
    allItems = document.features || [];
    allItems.forEach(normalizeLegacyAutomaticGrade);
    await deriveMissingGrades(allItems);
    populateModelFilter();
    items = allItems.filter(matchesFilters);
    const preferredPosition = items.findIndex(
      (item) => metadata(item)._review_item_id === preferredItemId,
    );
    position = preferredPosition >= 0 ? preferredPosition : 0;
    resetSelection();
    if (resetHistory) {
      viewHistory = [];
      historyReady = false;
    }
    configureWms();
    rebuildCollectionLayer();
    render({ fitChips });
  }

  function move(offset) {
    if (!items.length) return;
    position = (position + offset + items.length) % items.length;
    resetSelection();
    render({ moveMap: true });
  }

  function goToItem(value) {
    const query = value.trim();
    if (!query) {
      setMessage("Indica una posició o un ID de màscara.");
      return;
    }
    let targetPosition = -1;
    if (/^\d+$/.test(query)) {
      const requested = Number(query);
      if (requested >= 1 && requested <= items.length) {
        targetPosition = requested - 1;
      } else {
        setMessage(`La posició ha d’estar entre 1 i ${items.length}.`);
        return;
      }
    } else {
      const normalized = query.toLowerCase();
      const exactPosition = items.findIndex(
        (item) => itemId(item).toLowerCase() === normalized,
      );
      const matches = items
        .map((item, index) => [itemId(item), index])
        .filter(([id]) => id.toLowerCase().includes(normalized));
      if (exactPosition >= 0) {
        targetPosition = exactPosition;
      } else if (matches.length === 1) {
        targetPosition = matches[0][1];
      } else if (matches.length > 1) {
        setMessage("L’ID parcial coincideix amb més d’una màscara.");
        return;
      } else if (allItems.some(
        (item) => itemId(item).toLowerCase().includes(normalized),
      )) {
        setMessage("La màscara existeix però queda fora dels filtres actuals.");
        return;
      } else {
        setMessage("No s’ha trobat cap màscara amb aquest ID.");
        return;
      }
    }
    setMessage();
    position = targetPosition;
    resetSelection();
    render({ moveMap: true });
  }

  async function mutate(action, payload = {}) {
    const targets = selectedItems();
    if (!targets.length) return;
    if (managedReview()) {
      const activeId = itemId(current());
      const document = await request(
        workspaceApi(
          `/collections/${encodeURIComponent(collectionId())}/reviews/batch`,
        ),
        {
          method: "POST",
          body: JSON.stringify({
            items: targets.map((item) => ({
              item_id: itemId(item),
              assignment_version: metadata(item)._review_assignment_version,
            })),
            decision: action === "accept"
              ? "include"
              : action === "remove"
              ? "remove"
              : "uncertain",
            ...payload,
          }),
        },
      );
      allItems = document.features || [];
      allItems.forEach(normalizeLegacyAutomaticGrade);
      await deriveMissingGrades(allItems);
      populateModelFilter();
      selectedItemIds.clear();
      await loadWorkflowSummary();
      applyFilters({
        preferredItemId: null,
        fallbackPosition: position,
        moveMap: true,
      });
      if (itemId(current()) === activeId && items.length > 1) move(1);
      return;
    }
    const activeId = itemId(current());
    const activeRemainsVisible = matchesFilters(current());
    const document = await request(
      workspaceApi(
        `/collections/${encodeURIComponent(collectionId())}/items/batch/${encodeURIComponent(action)}`,
      ),
      {
        method: "POST",
        body: JSON.stringify({
          items: targets.map((item) => ({
            item_id: itemId(item),
            version: metadata(item)._review_version,
          })),
          ...payload,
        }),
      },
    );
    (document.features || []).forEach(replaceItem);
    const updatedActive = allItems.find((item) => itemId(item) === activeId);
    const remainsVisible = updatedActive
      ? matchesFilters(updatedActive)
      : activeRemainsVisible;
    selectedItemIds.clear();
    applyFilters({
      preferredItemId: null,
      fallbackPosition: remainsVisible ? position + 1 : position,
      moveMap: true,
    });
  }

  async function guarded(operation, busyLabel = null) {
    try {
      setMessage();
      if (busyLabel) setBusy(true, busyLabel);
      await operation();
      if (busyLabel) setBusy(false);
    } catch (error) {
      if (busyLabel) hideBusy();
      setMessage(error.message);
      if (/version conflict/i.test(error.message)) {
        editingLayers.forEach((layer) => layer.pm.disable());
        editingLayers = [];
        originalGeometryById = new Map();
        mode = null;
        await loadItems();
      }
    }
  }

  function syncSelectionToolState() {
    const boxEnabled = boxInteractionEnabled() && mode === null && !busy;
    map.getContainer().classList.toggle("box-selection-active", boxEnabled);
    if (boxEnabled || boxSelecting) map.dragging.disable();
    else map.dragging.enable();
  }

  function clearBoxSelectionLayer() {
    if (boxSelectionLayer) map.removeLayer(boxSelectionLayer);
    boxSelectionLayer = null;
    boxStart = null;
    boxStartPoint = null;
    boxSelecting = false;
    boxOperation = null;
  }

  function completeBoxSelection(mouseEvent) {
    if (!boxSelecting || !boxStart || !boxStartPoint) return;
    const endPoint = map.mouseEventToContainerPoint(mouseEvent);
    const moved = boxStartPoint.distanceTo(endPoint) >= 4;
    const bounds = L.latLngBounds(
      boxStart,
      map.containerPointToLatLng(endPoint),
    );
    const operation = boxOperation;
    if (moved && operation === "zoom") {
      suppressSelectionClick = true;
      window.setTimeout(() => { suppressSelectionClick = false; }, 0);
      boxZoomMode = false;
      clearBoxSelectionLayer();
      viewPreset = null;
      applyingViewPreset = true;
      try {
        map.fitBounds(bounds, { maxZoom: 24, animate: false });
      } finally {
        applyingViewPreset = false;
      }
      syncSelectionToolState();
      updateButtons();
      return;
    }
    if (moved) {
      const matchedIds = [];
      collectionLayer?.eachLayer((layer) => {
        if (layer.getBounds().intersects(bounds)) {
          matchedIds.push(itemId(layer.feature));
        }
      });
      const additive = multiSelectMode || mouseEvent.ctrlKey || mouseEvent.metaKey;
      if (!additive) selectedItemIds.clear();
      matchedIds.forEach((selectedId) => selectedItemIds.add(selectedId));
      if (!selectedItemIds.has(itemId(current()))) {
        const firstSelected = items.findIndex(
          (item) => selectedItemIds.has(itemId(item)),
        );
        if (firstSelected >= 0) position = firstSelected;
        else resetSelection();
      }
      suppressSelectionClick = true;
      window.setTimeout(() => { suppressSelectionClick = false; }, 0);
      boxSelectButtonMode = false;
    }
    clearBoxSelectionLayer();
    syncSelectionToolState();
    if (operation === "select") render();
    else updateButtons();
  }

  map.on("mousedown", (event) => {
    if (!boxInteractionEnabled() || mode !== null || busy) return;
    boxSelecting = true;
    boxOperation = boxSelectionEnabled() ? "select" : "zoom";
    boxStart = event.latlng;
    boxStartPoint = map.mouseEventToContainerPoint(event.originalEvent);
    boxSelectionLayer = L.rectangle([boxStart, boxStart], {
      color: boxOperation === "zoom" ? humanReviewColors.accepted : selectionColor,
      weight: 1.5,
      dashArray: "5 4",
      fillColor: boxOperation === "zoom" ? humanReviewColors.accepted : selectionColor,
      fillOpacity: 0.18,
      interactive: false,
      className: "selection-box",
    }).addTo(map);
    map.dragging.disable();
    L.DomEvent.preventDefault(event.originalEvent);
  });

  document.addEventListener("mousemove", (event) => {
    if (!boxSelecting || !boxStart || !boxSelectionLayer) return;
    const end = map.containerPointToLatLng(
      map.mouseEventToContainerPoint(event),
    );
    boxSelectionLayer.setBounds(L.latLngBounds(boxStart, end));
  });
  document.addEventListener("mouseup", completeBoxSelection);

  ui["multi-select"].addEventListener("click", () => {
    multiSelectMode = !multiSelectMode;
    updateButtons();
  });
  ui["box-select"].addEventListener("click", () => {
    boxSelectButtonMode = !boxSelectButtonMode;
    if (boxSelectButtonMode) boxZoomMode = false;
    updateButtons();
  });
  ui["box-zoom"].addEventListener("click", () => {
    viewPreset = null;
    boxZoomMode = !boxZoomMode;
    if (boxZoomMode) boxSelectButtonMode = false;
    updateButtons();
  });
  ui["split-view"].addEventListener("click", () => {
    splitViewEnabled = !splitViewEnabled;
    const mapShell = document.querySelector(".map-shell");
    mapShell.classList.toggle("split-view", splitViewEnabled);
    document.getElementById("overview-map").hidden = !splitViewEnabled;
    ui["overview-scale"].parentElement.hidden = !splitViewEnabled;
    if (
      splitViewEnabled
      && wmsLayer
      && map.hasLayer(wmsLayer)
      && overviewWmsLayer
      && !overviewMap.hasLayer(overviewWmsLayer)
    ) {
      overviewWmsLayer.addTo(overviewMap);
    } else if (!splitViewEnabled && overviewWmsLayer) {
      overviewMap.removeLayer(overviewWmsLayer);
    }
    if (splitViewEnabled && map.hasLayer(evidenceGroups.origins)) {
      overviewOriginsGroup.addTo(overviewMap);
    } else {
      overviewMap.removeLayer(overviewOriginsGroup);
    }
    window.requestAnimationFrame(() => {
      map.invalidateSize({ pan: false });
      overviewMap.invalidateSize({ pan: false });
      syncOverviewFromDetail();
    });
    updateButtons();
  });
  ui["overview-scale"].addEventListener("change", () => {
    overviewZoomOffset = Math.log2(Number(ui["overview-scale"].value));
    syncOverviewFromDetail();
  });

  ui.previous.addEventListener("click", () => move(-1));
  ui.next.addEventListener("click", () => move(1));
  ui.accept.addEventListener("click", () => guarded(
    () => mutate("accept"),
    "Desant l’acceptació al GeoPackage…",
  ));
  ui.undo.addEventListener("click", () => guarded(
    () => mutate("undo"),
    "Desfent l’últim canvi…",
  ));
  ui.remove.addEventListener("click", () => {
    ui["remove-form"].reset();
    ui["remove-other-text"].disabled = true;
    ui["remove-error"].textContent = "";
    ui["remove-title"].textContent = selectionSize() === 1
      ? "Descarta la màscara"
      : `Descarta ${selectionSize()} màscares`;
    ui["remove-dialog"].showModal();
    ui["remove-form"].querySelector('input[name="removal-reason"]').focus();
  });
  ui["remove-other-toggle"].addEventListener("change", () => {
    const enabled = ui["remove-other-toggle"].checked;
    ui["remove-other-text"].disabled = !enabled;
    if (enabled) ui["remove-other-text"].focus();
    else ui["remove-other-text"].value = "";
  });
  ui["remove-cancel"].addEventListener("click", () => {
    ui["remove-dialog"].close();
  });
  ui["remove-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    const reasons = [...ui["remove-form"].querySelectorAll(
      'input[name="removal-reason"]:checked',
    )].map((input) => input.value);
    if (!reasons.length) {
      ui["remove-error"].textContent = "Selecciona almenys un motiu.";
      return;
    }
    const otherReason = ui["remove-other-text"].value.trim();
    if (reasons.includes("other") && !otherReason) {
      ui["remove-error"].textContent = "Descriu el motiu Other en anglès.";
      ui["remove-other-text"].focus();
      return;
    }
    const storedReasons = reasons
      .filter((reason) => reason !== "other")
      .concat(reasons.includes("other") ? [`other: ${otherReason}`] : []);
    ui["remove-dialog"].close();
    guarded(
      () => mutate("remove", { reason: storedReasons.join("; ") }),
      "Desant el descart al GeoPackage…",
    );
  });
  ui.doubt.addEventListener("click", () => {
    ui["doubt-note"].value = "";
    ui["doubt-description"].textContent = managedReview()
      ? "El dubte es desa dins de la teua revisió i el podràs consultar amb el filtre corresponent."
      : "La màscara continuarà pendent i no entrarà en exports de treball revisat.";
    ui["doubt-dialog"].returnValue = "";
    ui["doubt-dialog"].showModal();
  });
  ui["doubt-dialog"].addEventListener("close", () => {
    const category = ui["doubt-dialog"].returnValue;
    if (!category) return;
    guarded(
      () => mutate("follow-up", {
        category,
        note: ui["doubt-note"].value,
      }),
      "Desant el seguiment pendent…",
    );
  });

  ui.edit.addEventListener("click", () => {
    if (mode !== "edit") {
      if (!map.hasLayer(reviewDisplayGroup)) reviewDisplayGroup.addTo(map);
      mode = "edit";
      editingLayers = [];
      originalGeometryById = new Map();
      collectionLayer.eachLayer((layer) => {
        const layerItemId = itemId(layer.feature);
        if (!selectedItemIds.has(layerItemId)) return;
        editingLayers.push(layer);
        originalGeometryById.set(
          layerItemId,
          JSON.stringify(layer.toGeoJSON().geometry),
        );
        layer.pm.enable({ allowSelfIntersection: false });
      });
      updateButtons();
      return;
    }
    guarded(async () => {
      const edits = editingLayers.flatMap((layer) => {
        const layerItemId = itemId(layer.feature);
        const geometry = layer.toGeoJSON().geometry;
        if (JSON.stringify(geometry) === originalGeometryById.get(layerItemId)) {
          return [];
        }
        const item = allItems.find((candidate) => itemId(candidate) === layerItemId);
        return [{
          item_id: layerItemId,
          version: metadata(item)._review_version,
          geometry,
        }];
      });
      editingLayers.forEach((layer) => layer.pm.disable());
      if (!edits.length) {
        editingLayers = [];
        originalGeometryById = new Map();
        mode = null;
        render();
        return;
      }
      let document;
      try {
        document = await request(
          workspaceApi(
            `/collections/${encodeURIComponent(collectionId())}/items/batch/geometry`,
          ),
          {
            method: "PUT",
            body: JSON.stringify({ items: edits, crs: "EPSG:4326" }),
          },
        );
      } catch (error) {
        editingLayers.forEach((layer) => {
          layer.pm.enable({ allowSelfIntersection: false });
        });
        throw error;
      }
      const activeId = itemId(current());
      editingLayers = [];
      originalGeometryById = new Map();
      mode = null;
      if (managedReview()) {
        await loadGeometryProposals();
        await loadItems(activeId, { fitChips: false, resetHistory: false });
        setMessage("Proposta d’edició desada sense modificar la geometria compartida.");
      } else {
        (document.features || []).forEach(replaceItem);
        applyFilters({ preferredItemId: activeId });
      }
    }, managedReview()
      ? "Desant la proposta geomètrica al GeoPackage…"
      : "Desant la geometria al GeoPackage…");
  });

  ui.draw.addEventListener("click", () => {
    if (mode === "draw") {
      map.pm.disableDraw("Polygon");
      mode = null;
    } else {
      mode = "draw";
      map.pm.enableDraw("Polygon", { allowSelfIntersection: false });
    }
    updateButtons();
  });

  map.on("pm:create", (event) => guarded(async () => {
    map.pm.disableDraw("Polygon");
    const geometry = event.layer.toGeoJSON().geometry;
    map.removeLayer(event.layer);
    const reference = metadata(current());
    const created = await request(workspaceApi(
      `/collections/${encodeURIComponent(collectionId())}/items/manual`,
    ), {
      method: "POST",
      body: JSON.stringify({
        geometry,
        crs: "EPSG:4326",
        properties: {
          source_sample_ids: sampleIdsFor(current()),
          source_chip_refs: Array.isArray(reference.source_chip_refs)
            ? reference.source_chip_refs
            : [],
          created_from_review_item_id: reference._review_item_id,
        },
      }),
    });
    mode = null;
    await loadItems(
      managedReview()
        ? reference._review_item_id
        : metadata(created)._review_item_id,
      { fitChips: false, resetHistory: false },
    );
    if (managedReview()) {
      await loadGeometryProposals();
      setMessage("Proposta de màscara nova desada per a la consolidació posterior.");
    }
  }, managedReview()
    ? "Desant la proposta de màscara nova…"
    : "Creant la nova geometria al GeoPackage…"));

  ui["fit-chips"].addEventListener("click", () => guarded(async () => {
    const item = current();
    if (!item) return;
    viewPreset = "chips";
    updateButtons();
    if (!currentChipBounds?.isValid()) await loadEvidence(item);
    if (viewPreset !== "chips" || itemId(current()) !== itemId(item)) return;
    const bounds = currentChipBounds?.isValid()
      ? currentChipBounds.pad(0.06)
      : L.geoJSON(item).getBounds().pad(2.5);
    applyingViewPreset = true;
    try {
      map.fitBounds(bounds, { maxZoom: 22, animate: false });
    } finally {
      applyingViewPreset = false;
    }
  }));

  ui["fit-current"].addEventListener("click", () => {
    const item = current();
    if (!item) return;
    const bounds = L.latLngBounds();
    collectionLayer?.eachLayer((layer) => {
      if (selectedItemIds.has(itemId(layer.feature))) {
        bounds.extend(layer.getBounds());
      }
    });
    if (!bounds.isValid()) bounds.extend(L.geoJSON(item).getBounds());
    if (bounds.isValid()) {
      viewPreset = "current";
      applyingViewPreset = true;
      updateButtons();
      try {
        map.fitBounds(bounds.pad(0.35), { maxZoom: 23, animate: false });
      } finally {
        applyingViewPreset = false;
      }
    }
  });

  ui["previous-view"].addEventListener("click", () => {
    const previousView = viewHistory.pop();
    if (!previousView) return;
    viewPreset = null;
    restoringView = true;
    map.setView([previousView.lat, previousView.lng], previousView.zoom, { animate: false });
    window.setTimeout(() => {
      restoringView = false;
      updateButtons();
    }, 0);
    updateButtons();
  });

  ui["goto-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    goToItem(ui["goto-input"].value);
  });
  ui["export-reviewed"].addEventListener("click", () => guarded(async () => {
    const exported = await request(workspaceApi(
      `/collections/${encodeURIComponent(collectionId())}/export.geojson?reviewed_only=true`,
    ));
    const count = exported.features.length;
    if (!count) {
      setMessage("Encara no hi ha màscares acceptades amb revisió final per exportar. Amb diversos revisors, cal que tots envien el dictamen de cada màscara.");
      return;
    }
    const blob = new Blob([JSON.stringify(exported, null, 2)], {
      type: "application/geo+json",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    const name = `${activeWorkspace?.project_slug || "salabret"}-${collectionId()}-reviewed`;
    link.href = url;
    link.download = `${name.replace(/[^a-zA-Z0-9_.-]/g, "-")}.geojson`;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    setMessage(`Exportació preparada: ${count} màscares revisades. Comprova les descàrregues del navegador.`);
  }, "Comprovant i exportant les màscares revisades…"));
  ui["reviewer-open"].addEventListener("click", () => {
    ui["reviewer-form"].reset();
    ui["reviewer-error"].textContent = "";
    ui["reviewer-dialog"].showModal();
    ui["reviewer-name"].focus();
  });
  const summaryPreference = "salabret-active-mask-summary";
  function setMaskSummaryVisible(visible) {
    ui["active-mask-summary"].hidden = !visible;
    ui["toggle-mask-summary"].setAttribute("aria-expanded", String(visible));
    ui["toggle-mask-summary"].setAttribute("aria-pressed", String(visible));
  }
  setMaskSummaryVisible(window.localStorage.getItem(summaryPreference) !== "false");
  ui["toggle-mask-summary"].addEventListener("click", () => {
    const visible = ui["active-mask-summary"].hidden;
    setMaskSummaryVisible(visible);
    window.localStorage.setItem(summaryPreference, String(visible));
  });
  const inspectionControls = document.querySelector(".map-inspection-controls");
  L.DomEvent.disableClickPropagation(inspectionControls);
  L.DomEvent.disableScrollPropagation(inspectionControls);
  ui["reviewer-cancel"].addEventListener("click", () => {
    ui["reviewer-dialog"].close();
  });
  ui["reviewer-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    const displayName = ui["reviewer-name"].value.trim();
    if (!displayName) {
      ui["reviewer-error"].textContent = "Escriu el nom del nou revisor.";
      return;
    }
    guarded(async () => {
      const created = await request(workspaceApi("/reviewers"), {
        method: "POST",
        body: JSON.stringify({ display_name: displayName }),
      });
      ui["reviewer-name"].value = "";
      await loadReviewers(created.reviewer_id);
      window.localStorage.setItem(reviewerStorageKey(), created.reviewer_id);
      await loadWorkflowSummary();
      ui["reviewer-dialog"].close();
      await loadItems();
    }, "Registrant el revisor al GeoPackage…");
  });
  ui.reviewer.addEventListener("change", () => guarded(async () => {
    activeReviewer = reviewers.find(
      (reviewer) => reviewer.reviewer_id === ui.reviewer.value,
    ) || null;
    if (activeReviewer) {
      window.localStorage.setItem(
        reviewerStorageKey(),
        activeReviewer.reviewer_id,
      );
    } else {
      window.localStorage.removeItem(reviewerStorageKey());
    }
    await loadGeometryProposals();
    await loadItems();
  }));
  ui["reviewer-remove"].addEventListener("click", () => guarded(async () => {
    if (!activeReviewer) return;
    const reviewerId = activeReviewer.reviewer_id;
    await request(workspaceApi(`/reviewers/${encodeURIComponent(reviewerId)}`), {
      method: "DELETE",
    });
    window.localStorage.removeItem(reviewerStorageKey());
    activeReviewer = null;
    await loadReviewers();
    await loadWorkflowSummary();
    await loadItems();
  }, "Eliminant el nom del GeoPackage…"));
  ui["proposal-list"].addEventListener("click", (event) => {
    const button = event.target.closest("button[data-proposal-action]");
    if (!button) return;
    const proposalId = button.dataset.proposalId;
    const proposal = geometryProposals.find(
      (feature) => String(feature.id) === proposalId,
    );
    if (!proposal) return;
    if (button.dataset.proposalAction === "focus") {
      const bounds = L.geoJSON(proposal).getBounds();
      if (bounds.isValid()) map.fitBounds(bounds.pad(0.2), { maxZoom: 22 });
    }
  });
  ui.project?.addEventListener("change", () => {
    const url = new URL(window.location.href);
    url.searchParams.set("project", ui.project.value);
    url.searchParams.delete("workspace");
    window.location.assign(url);
  });

  function updateWorkbenchNavigation(unified) {
    if (!unified) return;
    const projectKey = ui.project.value;
    const encodedProject = encodeURIComponent(projectKey);
    ui["workbench-navigation"].hidden = false;
    ui["execution-link"].href = projectKey.startsWith("external:")
      ? "/segment"
      : `/segment?project=${encodedProject}`;
    ui["review-link"].href = `/review?project=${encodedProject}`;
    ui["analysis-link"].href = `/analysis?project=${encodedProject}`;
  }

  function invalidateMapSizes() {
    window.requestAnimationFrame(() => {
      map.invalidateSize({ pan: false });
      overviewMap.invalidateSize({ pan: false });
    });
  }

  ui.collection.addEventListener("change", () => guarded(async () => {
    await loadWorkflowSummary();
    await loadItems();
  }));
  [ui["status-filter"], ui["model-filter"], ui["grade-filter"]].forEach((filter) => {
    filter.addEventListener("change", () => {
      const selectedId = metadata(current())._review_item_id;
      applyFilters({ preferredItemId: selectedId, moveMap: true });
      renderGeometryProposals();
    });
  });
  [ui["work-tab"], ui["metadata-tab"]].forEach((tab) => {
    tab.addEventListener("click", () => {
      [ui["work-tab"], ui["metadata-tab"]].forEach((candidate) => {
        const selected = candidate === tab;
        candidate.setAttribute("aria-selected", String(selected));
        ui[candidate.getAttribute("aria-controls")].hidden = !selected;
      });
    });
  });
  document.addEventListener("keydown", (event) => {
    const target = event.target;
    const typing = target.matches("input, textarea, select") || target.isContentEditable;
    if (event.key === "Shift" && !typing && mode === null && !busy) {
      shiftPressed = true;
      updateButtons();
      return;
    }
    if (typing || mode !== null || busy) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
      event.preventDefault();
      if (!ui.undo.disabled) ui.undo.click();
    } else if (event.key === "Escape") {
      event.preventDefault();
      boxSelectButtonMode = false;
      boxZoomMode = false;
      multiSelectMode = false;
      clearBoxSelectionLayer();
      resetSelection();
      render();
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (!ui.accept.disabled) {
        guarded(() => mutate("accept"), "Desant l’acceptació al GeoPackage…");
      }
    } else if (event.key === "Delete") {
      event.preventDefault();
      ui.remove.click();
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      event.preventDefault();
      move(-1);
    } else if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      event.preventDefault();
      move(1);
    }
  });
  document.addEventListener("keyup", (event) => {
    if (event.key !== "Shift") return;
    shiftPressed = false;
    updateButtons();
  });

  guarded(async () => {
    const unified = window.location.pathname === "/review";
    const parameters = new URLSearchParams(window.location.search);
    const requestedProject = parameters.get("project");
    const requestedWorkspace = parameters.get("workspace");
    if (unified) {
      const controlCatalog = await request("/api/control/catalog");
      workspaceGroups = controlCatalog.projects.map((project) => ({
        key: project.slug,
        label: project.name || project.slug,
        workspaces: project.execution?.reviewable && project.execution?.workspace_id ? [{
          workspace_id: project.execution.workspace_id,
          label: project.name || project.slug,
          project_name: project.name,
          project_slug: project.slug,
          run_kind: "project",
        }] : [],
      }));
      controlCatalog.external_workspaces.forEach((workspace) => {
        workspaceGroups.push({
          key: `external:${workspace.workspace_id}`,
          label: workspace.label || workspace.project_name || "Paquet extern",
          workspaces: [workspace],
        });
      });
    } else {
      const standaloneWorkspaces = await request("/api/workspaces");
      workspaceGroups = standaloneWorkspaces.map((workspace) => ({
        key: workspace.workspace_id,
        label: workspace.label,
        workspaces: [workspace],
      }));
      ui["project-label"].textContent = "Paquet de revisió";
    }
    ui["project-field"].hidden = false;
    invalidateMapSizes();
    ui.project.replaceChildren(...workspaceGroups.map((group) => {
      const option = document.createElement("option");
      option.value = group.key;
      option.textContent = group.label;
      const workspace = group.workspaces[0];
      option.title = [workspace?.project_name, workspace?.run_id, workspace?.run_kind]
        .filter(Boolean).join(" · ");
      return option;
    }));
    const requestedGroup = workspaceGroups.find((group) => (
      group.key === requestedProject
      || group.workspaces.some((entry) => entry.workspace_id === requestedWorkspace)
    ));
    if (requestedGroup) ui.project.value = requestedGroup.key;
    const activeGroup = workspaceGroups.find((group) => group.key === ui.project.value);
    activeWorkspace = activeGroup?.workspaces[0] || null;
    updateWorkbenchNavigation(unified);
    if (!activeWorkspace) {
      setMessage(unified
        ? "Aquest projecte està configurat però encara no té cap resultat revisable. Executa la configuració del projecte."
        : "No s’ha trobat cap paquet de revisió GPKG.");
      render();
      return;
    }
    const canonicalUrl = new URL(window.location.href);
    canonicalUrl.searchParams.set("project", ui.project.value);
    canonicalUrl.searchParams.delete("workspace");
    window.history.replaceState(null, "", canonicalUrl);
    await loadReviewers();
    collections = (await request(workspaceApi("/collections")))
      .filter((entry) => entry.purpose === "mask_output");
    ui.collection.replaceChildren(...collections.map((entry) => {
      const option = document.createElement("option");
      option.value = entry.collection_id;
      option.textContent = entry.name;
      return option;
    }));
    ui["collection-field"].hidden = collections.length <= 1;
    invalidateMapSizes();
    if (collections.length) {
      await loadWorkflowSummary();
      await loadItems();
    }
    else {
      setMessage("Aquest paquet no conté cap col·lecció de màscares.");
      render();
    }
  });
})();
