import {metadata, itemId, reviewModelLabel, detectionSummary, reviewModelLineage, enrichReviewModelEvidence} from './model-evidence.mjs';
import {automaticReviewGrade, selectionColor, gradeColor, humanReviewColors, humanReviewStatus, humanReviewLabel, automaticGradeLabel, normalizeLegacyAutomaticGrade} from './review-status.mjs';
import {renderMaskEvidence, renderMaskSummary, renderMetadataDetails, renderParcelDetails} from './mask-details.js';
import {createReviewMap, viewportLayers} from './map-layers.js';
import {evidenceStyle} from './evidence-layers.js';
import {reviewImagery} from './review-imagery.js';
import {mapCoverage} from './map-coverage.js';
import {referenceCatalogChanged} from './reference-maps.js';
import {splitter} from './split-pane.js';
import {workspaceActions} from './workspace-actions.js';
import {evidenceForCapture, sampleIdsFor} from './review-scope.mjs';
import {geometryHandles, rectangleInView} from './geometry-handles.js';
import {geometryCut} from './geometry-cut.js';
import {geometryPilot} from './geometry-pilot.js';
import {geometryPresets} from './geometry-presets.js';
import {captureMarkers} from './capture-markers.js';
import {captureDuplicates, DeferredCaptures} from './capture-duplicates.js';
import {captureBadge} from './review-symbols.js';
import {ALL_REVIEW, GENEROUS_REVIEW, assignedReview, reviewStrategyPicker} from './review-strategy.mjs';

(() => {
  "use strict";

  if (!window.L) {
    document.getElementById('phase-message').textContent = 'No s’ha pogut carregar el mapa. Pots tornar a Eixides.';
    return;
  }

  const {map, overviewMap, originIcon, reviewStatusLayer, reviewStatusClusters, reviewDisplayGroup, geometryProposalLayer,
    sampleScopedEvidence, evidenceGroups, overviewCoverage, layerControl} = createReviewMap(L);
  const markers = captureMarkers(L, map, reviewStatusLayer, reviewStatusClusters);
  for (const badge of document.querySelectorAll(".decision-legend [data-badge]")) {
    badge.innerHTML = captureBadge(badge.dataset.badge);
  }
  const geometryOptions = { allowSelfIntersection: false, snappable: false };
  map.pm?.setLang("ca", { tooltips: {
    firstVertex: "Fes clic per posar el primer vèrtex",
    continueLine: "Fes clic per continuar dibuixant",
    finishPoly: "Fes clic al primer vèrtex per tancar el polígon",
  } }, "en");

  const ui = Object.fromEntries([
    "project", "project-field", "project-label",
    "collection", "collection-field", "imagery", "counter",
    "reviewer", "reviewer-menu", "reviewer-form", "reviewer-name",
    "reviewer-add", "reviewer-open", "reviewer-remove", "reviewer-dialog",
    "reviewer-cancel", "reviewer-error", "reviewer-round-note",
    "workbench-navigation", "execution-link", "review-link", "analysis-link",
    "state", "automatic-state",
    "details", "imagery-details",
    "message", "previous", "next", "accept", "remove", "undo", "edit",
    "draw", "edit-label", "draw-label", "work-tab", "metadata-tab", "actions-tab",
    "work-panel", "metadata-panel", "actions-panel", "actions-dismiss", "status-filter", "model-filter", "grade-filter",
    "current-id", "fit-current", "fit-roi", "fit-coverage", "coverage-counts", "coverage-status", "box-zoom",
    "split-view", "overview-scale", "overview-comparison-frame",
    "previous-view", "busy", "goto-form", "goto-input", "goto-submit",
    "busy-label", "doubt", "doubt-dialog", "doubt-note", "doubt-description",
    "multi-select", "box-select", "selection-count",
    "remove-action", "remove-form", "remove-target", "remove-geometry-note", "remove-other-toggle",
    "remove-other-field", "remove-other-text", "remove-error", "remove-confirm", "remove-cancel",
    "omit-model", "omit-model-dialog", "omit-model-description",
    "geometry-action", "geometry-tools", "manual-tools", "simplify-target", "vertex-limit", "vertex-slider",
    "vertex-minimum", "save-geometry", "accept-geometry", "undo-geometry", "restore-geometry", "save-group-geometry",
    "shape-preview",
    "draft-navigation", "skip-draft-navigation", "stay-with-draft", "leave-draft",
    "cancel-geometry", "geometry-save-actions", "geometry-feedback", "reshape-tools", "magic-shape", "transform-tools", "split-geometry", "new-capture", "trim-capture",
    "review-save-controls", "review-save-status", "review-save",
    "geometry-title", "geometry-hint", "geometry-vertices", "geometry-handles",
    "geometry-freehand", "duplicate-capture",
    "geometry-pilot", "geometry-pilot-pixels",
    "proposal-section", "proposal-mode", "proposal-list",
    "toggle-mask-summary", "active-mask-summary", "active-mask-data",
    "mask-evidence", "selected-geometry-title", "parcel-metadata", "parcel-facts",
  ].map((id) => [id, document.getElementById(id)]));
  const actions = workspaceActions();
  const tabs = [ui["work-tab"], ui["metadata-tab"], ui["actions-tab"]];
  if (window.location.pathname === "/review") {
    document.body.classList.add("workbench");
  }
  let workspaceGroups = [];
  let activeWorkspace = null;
  let pilotReviewerId = "";
  let member = null;
  let collections = [];
  let reviewers = [];
  let activeReviewer = null;
  let geometryProposals = [];
  let ownEditedItemIds = new Set();
  let allItems = [];
  let items = [];
  let position = 0;
  let itemLayer = null;
  let selectedParcel = null;
  const parcelHighlight = L.geoJSON(null, {
    pane: "surveyParcels",
    interactive: false,
    pmIgnore: true,
    style: {color: selectionColor, weight: 4, fill: false},
  });
  let collectionLayer = null;
  let overviewCollectionLayer = null;
  let overviewOriginals = null;
  let originalsRequest = null;
  let loadedCollectionId;
  let splitViewEnabled = false;
  let overviewZoomOffset = Math.log2(Number(ui["overview-scale"].value));
  let resizingSplit = false;
  let mode = null;
  let busy = false;
  let busyTimer = null;
  const noticeTimers = new Map();
  const draftNavigationPreference = "salabret.review.skip-draft-navigation";
  let skipDraftNavigation = false;
  let pendingDraftNavigation;
  try { skipDraftNavigation = window.localStorage.getItem(draftNavigationPreference) === "true"; }
  catch { /* The warning stays active when storage is unavailable. */ }
  let evidenceLayers = [];
  let coverageBounds;
  let evidenceRequest = 0;
  let consensusGradeById = null;
  let currentRoiBounds = null;
  let viewHistory = [];
  let viewBeforeMove = null;
  let viewPreset = null;
  let applyingViewPreset = false;
  let restoringView = false;
  let historyReady = false;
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
  let geometryInput = null;
  const transformationPreference = "salabret.review.transformation";
  let preferredTransformation = null;
  try {
    const saved = window.localStorage.getItem(transformationPreference);
    if (saved === "vertices") preferredTransformation = saved;
    if (saved === "scale" || saved === "rotate") preferredTransformation = "scale";
  } catch { /* Keep the choice in this tab if storage is unavailable. */ }
  let drawingDraft = false;
  let draftReference = null;
  let pausedEdit = null;
  const copies = captureDuplicates(L, map, ui["duplicate-capture"], {
    scope: geometryDraftKey,
    source: () => ({reference: current(), geometry: selectedContour()}),
    create: addDuplicate,
    feedback: setMessage,
  });
  const deferred = new DeferredCaptures(geometryDraftKey);
  const geometryHistory = [];
  let parkedGeometryStep;
  const draftStyle = { color: selectionColor, weight: 3, fillOpacity: 0.12, className: "review-draft" };
  const cut = geometryCut(L, map, selectionColor, {
    preview: (geometry, cuts) => geometryPreviewRequest(geometry, "split", {cuts}),
    isBusy: () => busy,
    working: active => active ? setBusy(true, "Calculant el tall…") : hideBusy(),
    changed() {
      showGeometryHint();
      updateButtons();
    },
    feedback: text => setNotice("geometry-feedback", text),
    partLabel: count => `${count} ${pausedEdit ? "peces" : "captures"}`,
    applied(layer) {
      recordGeometryTool(layer, "split");
      rememberGeometryStep();
    },
  });
  const vertexEvents = "pm:markerdragend pm:vertexadded pm:vertexremoved";
  const transformHandles = geometryHandles(L, map, {
    changed(layer, tool) {
      recordGeometryTool(layer, tool);
      resetSimplification();
      rememberGeometryStep();
      updateButtons();
    },
    moving(layer, active) {
      if (geometryInput !== "vertices") return;
      // Rebuild Geoman's vertex markers at the translated positions.
      if (active) layer.pm.disable();
      else layer.pm.enable(geometryOptions);
    },
  });
  let simplifyBase;
  let removeTargets = [];
  let undoTarget = [];
  let saveState = null;
  let activeWrites = 0;
  let layerScope = "all";
  let scopedItem;
  let inEvidenceScope = () => true;
  const originalGeometryById = new Map();
  const geometryToolsByLayer = new Map();
  let pixelSizeM;
  const pilot = geometryPilot({
    toggle: ui["geometry-pilot"],
    pixels: ui["geometry-pilot-pixels"],
    shapes: ui["reshape-tools"],
  }, {
    preview: (shapeOperation, pixels) => previewGeometry("auto_edit", {shape_operation: shapeOperation, pixels}),
    update: updateButtons,
  });

  const tokens = getComputedStyle(document.documentElement);
  const maskFill = tokens.getPropertyValue('--fish').trim();
  const seedFill = tokens.getPropertyValue('--seed').trim();
  const contextLine = tokens.getPropertyValue('--context').trim();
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
  const distributedReview = () => assignedReview(currentCollection()?.review_policy);
  const sharedPool = () => currentCollection()?.review_policy === GENEROUS_REVIEW;
  let reviewPool = null;
  let reviewMembers = [];
  const poolParticipant = () => reviewPool?.reviewers.find(
    person => person.reviewer_id === activeReviewer?.reviewer_id,
  );
  const canAuthorCapture = () => !managedReview() || reviewMembers.some(
    person => person.reviewer_id === activeReviewer?.reviewer_id,
  );
  const observingRound = () => member?.permissions.manage && managedReview() && !canAuthorCapture();
  const personalQueue = () => managedReview() && !sharedPool() && !observingRound();
  const strategyPicker = reviewStrategyPicker((policy, reviewerIds, batchSize) => {
    if (busy || !collectionId() || !confirmReviewerChange()) return;
    return guarded(async () => {
      await request(workspaceApi(`/collections/${encodeURIComponent(collectionId())}/workflow`), {
        method: "POST",
        body: JSON.stringify({policy, reviewer_ids: reviewerIds, batch_size: batchSize}),
      });
      if (member) await loadReviewers();
      await loadWorkflowSummary();
      await loadItems();
    }, "Repartint les captures…");
  });
  const reviewerStore = () => window.SalabretSession?.current && location.pathname === '/review' ? sessionStorage : localStorage;
  const reviewerStorageKey = () => `salabret-reviewer:${workspaceId()}${location.pathname === '/review' && window.SalabretSession?.current ? ':' + window.SalabretSession.current.id : ''}`;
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

  const selectedItems = () => items.filter(
    (item) => selectedItemIds.has(itemId(item)),
  );
  const selectionSize = () => selectedItems().length;
  const sameRemovalSelection = () => {
    const selection = selectedItems();
    return selection.length === removeTargets.length
      && selection.every((item, index) => item === removeTargets[index]);
  };
  const selectionLabel = () => (
    selectionSize() === 1 ? "1 seleccionada" : `${selectionSize()} seleccionades`
  );
  const boxSelectionEnabled = () => boxSelectButtonMode || shiftPressed;
  const boxInteractionEnabled = () => boxSelectionEnabled() || boxZoomMode;
  const canChangeSelection = () => mode !== "create" && !busy
    && !cut.drawing && !transformHandles.dragging;
  const additiveSelection = (event) => multiSelectMode || event.ctrlKey || event.metaKey;
  const actionableAssignment = feature => !managedReview() || metadata(feature)._review_rights?.decide === true;
  const ownManualCapture = feature =>
    managedReview() && actionableAssignment(feature) && !metadata(feature)._review_assignment_id;
  const canPublishContour = feature => !managedReview() || metadata(feature)._review_rights?.publish_contour === true;
  const canAcceptContours = () => !managedReview()
    || (selectionSize() > 0 && selectedItems().every(canPublishContour))
    || (editingLayers.some(layer => ownManualCapture(layer.feature))
      && editingLayers.every(layer => canPublishContour(layer.feature)
        || (actionableAssignment(layer.feature) && !geometryChanged(layer))));
  const isPending = (feature) => managedReview() && !observingRound() && !ownManualCapture(feature)
    ? metadata(feature)._review_assignment_state === "assigned"
    : metadata(feature)._review_state === "pending";
  const isPoolWork = (feature) => actionableAssignment(feature) && isPending(feature) && !metadata(feature)._review_own_decision
    && !metadata(feature).review_follow_up;
  function pendingForModel() {
    const model = ui["model-filter"].value;
    return allItems.filter((item) => {
      if (!actionableAssignment(item) || !isPending(item)) return false;
      const lineage = reviewModelLineage(metadata(item));
      return lineage.length === 1 && lineage[0] === model;
    });
  }
  const resetSelection = () => {
    selectedParcel = null;
    parcelHighlight.remove().clearLayers();
    selectedItemIds = new Set(current() ? [itemId(current())] : []);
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
  function updateAutomaticState(properties) {
    const grade = automaticReviewGrade(properties);
    ui["automatic-state"].textContent = [
      automaticGradeLabel(grade),
      detectionSummary(properties),
    ].filter(Boolean).join(" · ");
    ui["automatic-state"].className = `state${grade ? ` is-${grade}` : ""}`;
  }

  function matchesReviewFilter(properties, status) {
    if (status === "all") return true;
    if (!personalQueue()
        || (properties._review_can_revise && !properties._review_assignment_id)) {
      return humanReviewStatus(properties) === status;
    }
    const ownDecision = properties._review_own_decision;
    const ownContribution = properties.review_contribution_reviewer_id
      === activeReviewer?.reviewer_id;
    return (status === "pending" && properties._review_assignment_state === "assigned" && ownDecision !== "uncertain")
      || (status === "accepted" && ownDecision === "include")
      || (status === "removed" && ownDecision === "remove")
      || (status === "doubt" && ownDecision === "uncertain")
      || (status === "edited" && (
        ownEditedItemIds.has(properties._review_item_id)
        || (distributedReview() && ownDecision === "include" && properties._review_geometry_edited)
        || (ownContribution && properties.review_contribution?.kind === "edit")
      ))
      || (status === "manual" && ownContribution
        && properties.review_contribution?.kind === "new");
  }

  function matchesFilters(item, {
    status = ui["status-filter"].value, model = ui["model-filter"].value, grade = ui["grade-filter"].value,
  } = {}) {
    const properties = metadata(item);
    if (properties._review_decision === "remove" && properties._review_removal_reason === "split_undone") {
      return false;
    }
    const automaticGrade = automaticReviewGrade(properties);
    const gradeMatches = grade === "all"
      || (grade === "none" && !automaticGrade)
      || automaticGrade === grade;
    const modelLineage = reviewModelLineage(properties);
    const modelMatches = model === "all"
      || (model === "none" && modelLineage.length === 0)
      || modelLineage.includes(model);
    return gradeMatches && modelMatches && matchesReviewFilter(properties, status);
  }

  function filteredItems() {
    allItems = deferred.order(allItems, itemId, isPending);
    if (personalQueue()) return allItems.filter(item => matchesFilters(item));
    const filter = ui["status-filter"];
    const selected = filter.value;
    const counts = {all: 0};
    const visible = allItems.filter(item => {
      if (!matchesFilters(item, {status: "all"})) return false;
      const status = humanReviewStatus(metadata(item));
      counts.all += 1;
      counts[status] = (counts[status] || 0) + 1;
      return selected === "all" || selected === status;
    });
    for (const option of filter.options) {
      option.textContent = `${option.dataset.label} (${counts[option.value] || 0})`;
    }
    return visible;
  }

  function applyFilters({
    preferredItemId = metadata(current())._review_item_id,
    fallbackPosition = position,
    moveMap = false,
  } = {}) {
    const previousId = itemId(current());
    if (selectedParcel) resetSelection();
    items = filteredItems();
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
    render({ moveMap: moveMap && (preferredPosition < 0 || itemId(current()) !== previousId) });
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
    const selected = selectedItemIds.has(properties._review_item_id);
    const active = selected && properties._review_item_id === itemId(current());
    const decision = humanReviewColors[humanReviewStatus(properties)];
    const color = selected ? selectionColor : decision ?? gradeColor(properties, maskFill);
    return {
      color,
      weight: active ? 5 : selected ? 3.5 : 1.8,
      opacity: selected ? 1 : 0.78,
      dashArray: null,
      fillColor: decision ?? maskFill,
      fillOpacity: selected ? (decision ? 0.08 : 0) : decision ? 0.24 : 0.14,
      className: active
        ? "review-mask review-mask-active review-mask-selected"
        : selected
        ? "review-mask review-mask-selected"
        : "review-mask",
    };
  }

  function dismissDraftNavigation() {
    if (!pendingDraftNavigation) return false;
    pendingDraftNavigation = undefined;
    ui["draft-navigation"].hidden = true;
    return true;
  }

  ui["stay-with-draft"].addEventListener("click", dismissDraftNavigation);
  ui["leave-draft"].addEventListener("click", () => {
    const advance = pendingDraftNavigation;
    if (!advance || busy) return;
    if (ui["skip-draft-navigation"].checked) {
      skipDraftNavigation = true;
      try { window.localStorage.setItem(draftNavigationPreference, "true"); }
      catch { /* Keep the choice active in this tab. */ }
    }
    dismissDraftNavigation();
    advance();
  });

  function narrowGroup(selectedId) {
    const step = geometryHistory.at(-1);
    for (const [index, layer] of editingLayers.entries()) {
      const {feature} = layer;
      const id = itemId(feature);
      const draft = geometryChanged(layer) ? step.layers[index] : null;
      if (id !== selectedId && isPending(feature)) {
        deferred.defer(id, metadata(feature)._review_version, draft);
      } else if (id === selectedId && draft) {
        deferred.defer(id, metadata(feature)._review_version, draft, false);
      }
      setLayerGeometry(layer, feature.geometry);
    }
    multiSelectMode = boxSelectButtonMode = false;
    items = deferred.order(items, itemId, isPending);
  }

  function selectItem(index, { additive = false, moveMap = false, discardDraft = false } = {}) {
    const selected = items[index];
    if (!selected) return false;
    const selectedId = itemId(selected);
    if (mode === "edit") {
      if (selectedItemIds.size === 1 && selectedItemIds.has(selectedId)) {
        if (moveMap) render({moveMap: true});
        return true;
      }
      if (transformHandles.dragging) return false;
      const narrowing = !additive && !moveMap && editingLayers.length > 1 && selectedItemIds.has(selectedId)
        && editingLayers.every(layer => isPending(layer.feature) || !geometryChanged(layer)
          || itemId(layer.feature) === selectedId);
      if (narrowing) {
        narrowGroup(selectedId);
        index = items.indexOf(selected);
      } else if (geometryDraftChanged()) {
        if (!discardDraft && !skipDraftNavigation) {
          pendingDraftNavigation = () => selectItem(items.findIndex(item => itemId(item) === selectedId), {
            additive, moveMap, discardDraft: true,
          });
          ui["skip-draft-navigation"].checked = false;
          ui["draft-navigation"].hidden = false;
          return false;
        }
        for (const layer of editingLayers) setLayerGeometry(layer, layer.feature.geometry);
      }
      clearGeometryDraft();
    }
    if (selectedParcel) {
      resetSelection();
      additive = false;
    }
    if (!additive) {
      selectedItemIds = new Set([selectedId]);
      position = index;
    } else if (selectedItemIds.has(selectedId)) {
      if (selectedItemIds.size === 1) return false;
      selectedItemIds.delete(selectedId);
      if (itemId(current()) === selectedId) {
        position = items.findIndex((item) => selectedItemIds.has(itemId(item)));
      }
    } else {
      selectedItemIds.add(selectedId);
      position = index;
    }
    if (mode === "edit") beginSelectedEdit();
    render({ moveMap });
    return true;
  }

  function referenceCapture(feature) {
    const captures = feature.properties.captures;
    return captures.find(item => itemId(item) === itemId(current()))
      ?? captures.find(item => selectedItemIds.has(itemId(item)))
      ?? captures[0];
  }

  function referenceStyle(feature) {
    const item = referenceCapture(feature);
    const selected = selectedItemIds.has(itemId(item));
    return {...reviewItemStyle(item), weight: selected ? 3 : 1.5, fillOpacity: selected ? 0 : 0.10};
  }

  function rebuildOverviewCollectionLayer() {
    if (overviewCollectionLayer) overviewMap.removeLayer(overviewCollectionLayer);
    overviewCollectionLayer = null;
    if (!splitViewEnabled || !overviewOriginals) return;
    const visible = new Map(items.map(item => [itemId(item), item]));
    const features = overviewOriginals.flatMap(original => {
      const captures = original.properties.review_item_ids.map(id => visible.get(id)).filter(Boolean);
      return captures.length ? [{...original, properties: {captures}}] : [];
    });
    overviewCollectionLayer = L.geoJSON(
      { type: "FeatureCollection", features },
      {
        style: referenceStyle,
        pmIgnore: true,
        onEachFeature: (feature, layer) => {
          layer.on("click", (event) => {
            L.DomEvent.stopPropagation(event);
            if (!canChangeSelection()) return;
            const index = items.indexOf(referenceCapture(feature));
            if (index >= 0 && selectItem(index, {additive: additiveSelection(event.originalEvent)})) {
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

  async function loadOverviewOriginals() {
    if (!splitViewEnabled || overviewOriginals || originalsRequest || !collectionId()) return;
    const requestUrl = workspaceApi(`/collections/${encodeURIComponent(collectionId())}/original-geometries`);
    const loading = request(requestUrl, {cache: "no-store"});
    originalsRequest = loading;
    try {
      const {features} = await loading;
      if (originalsRequest !== loading) return;
      overviewOriginals = features;
      rebuildOverviewCollectionLayer();
      focusCurrentLayer();
    } catch (error) {
      if (originalsRequest === loading) setMessage(error.message);
    } finally {
      if (originalsRequest === loading) originalsRequest = null;
    }
  }

  function rebuildCollectionLayer() {
    if (mode === "edit") clearGeometryDraft();
    if (collectionLayer) reviewDisplayGroup.removeLayer(collectionLayer);
    collectionLayer = L.geoJSON(
      { type: "FeatureCollection", features: items },
      {
        style: reviewItemStyle,
        onEachFeature: (feature, layer) => {
          layer.on("click", (event) => {
            if (cut.drawing || drawingDraft) return;
            L.DomEvent.stopPropagation(event);
            if (suppressSelectionClick) return;
            const selected = items.findIndex(
              (item) => metadata(item)._review_item_id === metadata(feature)._review_item_id,
            );
            if (selected >= 0 && canChangeSelection()) {
              selectItem(selected, {additive: additiveSelection(event.originalEvent)});
            }
          });
        },
      },
    ).addTo(reviewDisplayGroup);
    markers.rebuild(collectionLayer);
    rebuildOverviewCollectionLayer();
    if (mode === "edit") beginSelectedEdit();
  }

  function focusCurrentLayer() {
    itemLayer = null;
    if (!collectionLayer) return;
    collectionLayer.setStyle(reviewItemStyle);
    overviewCollectionLayer?.setStyle(referenceStyle);
    const activeId = itemId(current());
    const outsideCaptureScope = id => layerScope === "capture" && id !== activeId && !selectedItemIds.has(id);
    const selectedLayers = [];
    collectionLayer.eachLayer((layer) => {
      const layerItemId = itemId(layer.feature);
      const selected = selectedItemIds.has(layerItemId);
      const active = selected && layerItemId === activeId;
      layer.getElement()?.classList.toggle("review-mask-selected", selected);
      layer.getElement()?.classList.toggle("review-mask-active", active);
      layer.getElement()?.classList.toggle("review-out-of-scope", outsideCaptureScope(layerItemId));
      if (selected) selectedLayers.push(layer);
      if (active) {
        itemLayer = layer;
      }
    });
    selectedLayers.forEach((layer) => layer.bringToFront());
    if (itemLayer) {
      itemLayer.bringToFront();
    }
    let activeReference = null;
    overviewCollectionLayer?.eachLayer(layer => {
      const id = itemId(referenceCapture(layer.feature));
      const selected = selectedItemIds.has(id);
      const active = selected && id === activeId;
      layer.getElement()?.classList.toggle("review-mask-selected", selected);
      layer.getElement()?.classList.toggle("review-mask-active", active);
      layer.getElement()?.classList.toggle("review-out-of-scope", outsideCaptureScope(id));
      if (selected) layer.bringToFront();
      if (active) activeReference = layer;
    });
    activeReference?.bringToFront();
    markers.show({selectedIds: selectedItemIds, activeId, visible: id => !outsideCaptureScope(id)});
  }

  async function request(url, options = {}) {
    const writing = options.method && options.method !== "GET" && !url.includes("/geometry-preview");
    if (writing) {
      activeWrites++;
      updateSaveStatus();
    }
    try {
      return await fetchDocument(url, options);
    } finally {
      if (writing) {
        if (!url.endsWith("/save-status")) await refreshSaveStatus();
        activeWrites--;
        updateSaveStatus();
      }
    }
  }

  async function fetchDocument(url, options) {
    const sessionHeaders = options.method && options.method !== 'GET' && location.pathname === '/review'
      ? await window.SalabretSession.headers(ui.project.value) : {};
    const response = await fetch(url, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...sessionHeaders,
        ...(member ? {"X-Salabret-Member": member.reviewer_id} : {}),
        ...(activeReviewer && !member
          ? { "X-Reviewer-ID": activeReviewer.reviewer_id }
          : {}),
        ...(options.headers || {}),
      },
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      throw Object.assign(new Error(error.detail || response.statusText), {status: response.status});
    }
    return response.json();
  }

  function configureStatusFilter() {
    const previous = ui["status-filter"].value;
    const options = personalQueue()
      ? [
        ["pending", "Per revisar"],
        ["accepted", "Acceptades per mi"],
        ["removed", "Descartades per mi"],
        ["doubt", "Marcades com a dubte"],
        ["edited", "Amb edició proposada"],
        ["manual", "Màscares noves proposades"],
        ["all", member?.permissions.manage ? "Totes les captures" : "Tota la meua revisió"],
      ]
      : [
        ["all", "Totes"], ["pending", "Pendents"],
        ["accepted", "Acceptades sense edició"], ["removed", "Descartades"],
        ["edited", "Editades"], ["manual", "Creades manualment"],
        ["doubt", "Amb dubtes"],
      ];
    ui["status-filter"].replaceChildren(...options.map(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.dataset.label = label;
      option.textContent = label;
      return option;
    }));
    ui["status-filter"].value = options.some(([value]) => value === previous)
      ? previous
      : options[0][0];
  }

  function populateReviewers(preferredReviewerId = null) {
    const selectedId = member?.reviewer_id || preferredReviewerId
      || activeReviewer?.reviewer_id
      || reviewerStore().getItem(reviewerStorageKey())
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
    ui["reviewer-menu"].hidden = Boolean(member);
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
    ui["proposal-mode"].textContent = distributedReview()
      ? "L’última edició desada s’aplicarà quan acceptes la captura."
      : "Edicions i màscares noves que has proposat durant la teua revisió.";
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
        features: visibleProposals.filter(feature => !(sharedPool() && feature.properties?._proposal_materialized_item_id)),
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

  async function refreshWorkflowSummary() {
    const collection = currentCollection();
    if (!collection) { strategyPicker.update(null); return; }
    const workflowSummary = await request(workspaceApi(
      `/collections/${encodeURIComponent(collectionId())}/workflow`,
    ));
    if (collection !== currentCollection()) return;
    collection.review_policy = workflowSummary.policy;
    reviewPool = workflowSummary.policy === GENEROUS_REVIEW ? workflowSummary : null;
    reviewMembers = workflowSummary.reviewers;
    strategyPicker.update(workflowSummary);
  }

  async function loadWorkflowSummary() {
    if (!ui['workbench-navigation'].hidden) { window.showReviewCount(workspaceId(), true); window.SalabretFlow.refresh(); }
    await refreshWorkflowSummary();
    configureStatusFilter();
    await loadGeometryProposals();
  }

  async function loadPoolCaptures(queue = null) {
    const participant = poolParticipant();
    const hasWork = queue
      ? queue.some(item => isPoolWork(item) && !ownManualCapture(item))
      : participant?.states?.pending > 0;
    const reserve = participant && reviewPool.unclaimed > 0 && !hasWork;
    const path = `/collections/${encodeURIComponent(collectionId())}/review-queue`;
    const result = reserve
      ? await request(workspaceApi(`${path}/claim?include_context=true`), {method: "POST"})
      : await request(workspaceApi(`${path}?include_context=true`));
    if (reserve) await refreshWorkflowSummary();
    return result.features || [];
  }

  function setNotice(id, value = "") {
    window.clearTimeout(noticeTimers.get(id));
    ui[id].textContent = value;
    if (value) {
      noticeTimers.set(id, window.setTimeout(() => setNotice(id), 6000));
    } else {
      noticeTimers.delete(id);
    }
  }

  function setMessage(value = "") {
    setNotice("message", value);
    if (ui["reviewer-dialog"].open) ui["reviewer-error"].textContent = value;
  }

  function setBusy(active, label = "Desant al GeoPackage…") {
    if (busyTimer) window.clearTimeout(busyTimer);
    busy = active;
    if (active) dismissDraftNavigation();
    document.body.setAttribute("aria-busy", String(active));
    ui.busy.classList.toggle("saved", !active);
    ui["busy-label"].textContent = active ? label : "Operació completada";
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

  function hasProvisionalChanges() {
    return mode === "create" || (mode === "edit" && geometryDraftChanged());
  }

  function geometryDraftKey() {
    return `salabret:draft:${workspaceId()}:${collectionId()}:${member?.reviewer_id || activeReviewer?.reviewer_id || ""}`;
  }

  window.addEventListener("salabret:before-patron-change", event => {
    if (busy || activeWrites || hasProvisionalChanges()) event.preventDefault();
  });
  window.addEventListener("salabret:people-changed", () => {
    const currentMember = window.SalabretSession.current?.member;
    if (currentMember?.reviewer_id !== member?.reviewer_id) location.reload();
    else if (currentMember) member = currentMember;
  });

  function cacheGeometryDraft() {
    if (!editingLayers.length) return false;
    const step = geometryHistory.at(-1);
    if (!step || drawingDraft || cut.pending || transformHandles.dragging) return false;
    if (parkedGeometryStep === step) return true;
    const reference = mode === "create" ? draftReference : current();
    try {
      sessionStorage.setItem(geometryDraftKey(), JSON.stringify({
        mode, reference: itemId(reference), initial: geometryHistory[0], step,
        pausedEdit,
        targets: mode === "create" ? [] : editingLayers.map(({feature}) => (
          {id: itemId(feature), version: metadata(feature)._review_version}
        )),
      }));
      parkedGeometryStep = step;
      return true;
    } catch { return false; }
  }

  function forgetGeometryDraft() {
    parkedGeometryStep = undefined;
    try { sessionStorage.removeItem(geometryDraftKey()); } catch { /* Storage is optional. */ }
  }

  function reopenGeometryDraft() {
    let draft;
    try { draft = JSON.parse(sessionStorage.getItem(geometryDraftKey())); }
    catch { return; }
    if (!draft) return;
    const targets = new Map(draft.targets.map(({id, version}) => [id, version]));
    const available = items.filter(item => (
      targets.has(itemId(item)) && targets.get(itemId(item)) === metadata(item)._review_version
    ));
    if (draft.mode === "edit" && available.length !== targets.size) {
      forgetGeometryDraft();
      setMessage("La versió d’alguna captura ha canviat i l’esborrany no s’ha aplicat.");
      return;
    }
    const index = items.findIndex(item => itemId(item) === (draft.pausedEdit?.itemId ?? draft.reference));
    if (index >= 0) position = index;
    if (draft.mode === "create" && canAuthorCapture()) {
      if (draft.pausedEdit || managedReview()) {
        resetSelection();
        startGeometryEdit();
        startCaptureDraft({
          reference: allItems.find(item => itemId(item) === draft.reference) ?? null,
          resume: draft.pausedEdit,
        });
      } else {
        ui.draw.click();
      }
      geometryHistory[0] = draft.initial;
    } else if (draft.mode === "edit" && !ui.edit.disabled && available.length && available.every(actionableAssignment)) {
      if (index < 0) position = items.indexOf(available[0]);
      selectedItemIds = new Set(targets.keys());
      startGeometryEdit();
    } else return;
    geometryHistory.push(draft.step);
    showGeometryStep(draft.step, "Esborrany recuperat d’aquesta pestanya.");
    render();
    ui["fit-current"].click();
  }

  function updateSaveStatus() {
    const draft = hasProvisionalChanges();
    const cached = draft && cacheGeometryDraft();
    if (!draft && parkedGeometryStep) forgetGeometryDraft();
    const state = ui["review-save-status"];
    const button = ui["review-save"];
    const pending = !saveState || saveState.layers_pending || saveState.wal_pending;
    ui["review-save-controls"].hidden = !activeWorkspace;
    state.dataset.pending = String(draft || activeWrites > 0 || pending);
    const label = activeWrites ? "Desant al GeoPackage…"
      : draft ? (cached ? "Canvis provisionals conservats en aquesta pestanya" : "Canvis provisionals sense desar")
      : !saveState ? "Desament sense confirmar"
      : saveState.wal_pending ? "Canvis confirmats · WAL pendent"
      : saveState.layers_pending ? "Canvis confirmats · capes SIG pendents" : "Tot desat";
    if (state.textContent !== label) state.textContent = label;
    button.title = "Força la sincronització de les decisions i els contorns confirmats al GeoPackage";
    button.disabled = busy || activeWrites > 0 || !pending;
  }

  async function refreshSaveStatus() {
    if (!activeWorkspace) return;
    const workspace = activeWorkspace;
    let status;
    try {
      status = await request(workspaceApi("/save-status"), {cache: "no-store"});
    } catch {
      status = null;
    }
    if (workspace !== activeWorkspace) return;
    saveState = status;
    updateSaveStatus();
  }

  let checkingProgress = false;
  let poolViewPending = false;
  window.setInterval(async () => {
    if (!activeWorkspace || document.hidden || busy || activeWrites || checkingProgress) return;
    checkingProgress = true;
    try {
      if (!saveState || saveState.layers_pending || saveState.wal_pending) await refreshSaveStatus();
      if (reviewPool) {
        const collection = currentCollection();
        const previous = reviewPool;
        await refreshWorkflowSummary();
        if (!reviewPool || collection !== currentCollection()) return;
        poolViewPending ||= previous.pending_count !== reviewPool.pending_count
          || previous.capture_count !== reviewPool.capture_count;
        if (poolViewPending && !busy && mode === null) {
          await loadItems(itemId(current()) || null, {fitRoi: false, resetHistory: false});
          poolViewPending = false;
        }
        renderReviewCounter();
      }
    } catch { /* The next visible refresh retries transient network errors. */ }
    finally { checkingProgress = false; }
  }, 4000);

  ui["review-save"].addEventListener("click", () => {
    guarded(async () => {
      try {
        saveState = await request(workspaceApi("/save-status"), {method: "POST"});
      } catch (error) {
        await refreshSaveStatus();
        throw error;
      }
      if (saveState.wal_pending || saveState.layers_pending) {
        setMessage("La sincronització encara és pendent. Torna-ho a provar quan el GeoPackage estiga lliure.");
      }
    }, "Sincronitzant el GeoPackage…");
  });

  window.addEventListener("beforeunload", (event) => {
    if (!activeWrites && (!hasProvisionalChanges() || cacheGeometryDraft())) return;
    event.preventDefault();
    event.returnValue = "";
  });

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

  function syncComparisonFromDetail() {
    if (!splitViewEnabled || resizingSplit) return;
    overviewMap.setView(
      map.getCenter(), Math.max(overviewMap.getMinZoom(), map.getZoom() - overviewZoomOffset), { animate: false },
    );
    scheduleComparisonFrame();
  }

  let comparisonFramePending = false;
  function scheduleComparisonFrame() {
    if (!splitViewEnabled || comparisonFramePending) return;
    comparisonFramePending = true;
    window.requestAnimationFrame(() => {
      comparisonFramePending = false;
      if (!splitViewEnabled) return;
      const frame = ui["overview-comparison-frame"];

      const size = map.getSize();
      const project = point => overviewMap.latLngToContainerPoint(map.containerPointToLatLng(point));
      const start = project(L.point(0, 0));
      const end = project(size);
      const center = project(size.divideBy(2));
      const extent = frame.querySelector(".comparison-extent");
      extent.setAttribute("x", start.x);
      extent.setAttribute("y", start.y);
      extent.setAttribute("width", end.x - start.x);
      extent.setAttribute("height", end.y - start.y);
      frame.querySelector(".comparison-crosshair").setAttribute(
        "d", `M${center.x - 6} ${center.y}h12 M${center.x} ${center.y - 6}v12`,
      );
    });
  }

  map.on("moveend", syncComparisonFromDetail);
  map.on("move zoom resize", scheduleComparisonFrame);
  overviewMap.on("move zoom resize", scheduleComparisonFrame);
  overviewMap.on("dragend", () => {
    if (splitViewEnabled) map.panTo(overviewMap.getCenter(), {animate: false});
  });

  function describeImagery(descriptor) {
    const layers = descriptor?.layers || descriptor?.layer;
    ui.imagery.textContent = descriptor?.label || "Sense ortofoto";
    const imageryValues = {
      Proveïdor: descriptor?.provider || "No indicat",
      Producte: ui.imagery.textContent,
      "Data / edició": descriptor?.date || descriptor?.year || descriptor?.edition || "No indicada",
      Capa: layers || "No configurada",
      Font: descriptor?.value ? "Raster local" : descriptor?.url || "No configurada",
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
  }

  const imagery = reviewImagery(L, map, overviewMap, describeImagery);
  const coverageMessages = {detail: '', context: ''};
  function removeEvidence(name) {
    const group = evidenceGroups[name];
    layerControl.removeLayer(group);
    if (overviewCoverage[name]) overviewMap.removeLayer(overviewCoverage[name]);
  }
  const coverage = mapCoverage(L, map, overviewMap, evidenceGroups, overviewCoverage, originIcon,
    {
      report({unavailable, message, overview}) {
        if (unavailable) {
          removeEvidence(unavailable);
          return;
        }
        coverageMessages[overview ? 'context' : 'detail'] = message;
        ui["coverage-status"].textContent = coverageMessages.detail || coverageMessages.context;
      },
      selectParcel(feature, event) {
        if (!canChangeSelection() || suppressSelectionClick || boxInteractionEnabled()) return;
        L.DomEvent.stopPropagation(event);
        if (returnToIndividual(event.originalEvent)) return;
        if (mode === "edit") {
          if (geometryChangesPending()) return;
          clearGeometryDraft();
          showGeometryHint();
        }
        selectedParcel = feature;
        selectedItemIds.clear();
        parcelHighlight.clearLayers().addData(feature).addTo(map);
        focusCurrentLayer();
        renderInspectedGeometry(current());
        updateButtons();
      },
    });

  async function configureCoverage(unified) {
    const {layers, bounds, counts, pixel_size_m} = await request(workspaceApi("/evidence/coverage"));
    pixelSizeM = pixel_size_m;
    evidenceLayers = layers;
    const paths = Object.fromEntries(viewportLayers.filter(name => layers.includes(name))
      .map(name => [name, workspaceApi(`/evidence/${name}`)]));
    if (!paths.source_seeds && unified) {
      paths.source_seeds = `/api/control/review-source-seeds/${encodeURIComponent(workspaceId())}`;
    }
    for (const name of Object.keys(evidenceGroups)) {
      if (!layers.includes(name) && !paths[name]) removeEvidence(name);
    }
    if (bounds) {
      const [west, south, east, north] = bounds;
      coverageBounds = L.latLngBounds([south, west], [north, east]);
      ui["coverage-counts"].textContent = [
        counts.roi_bounds && `${counts.roi_bounds.toLocaleString('ca')} ROI`,
        `${(counts.origins || 0).toLocaleString('ca')} llavors preparades`,
        `${(counts.chip_bounds || 0).toLocaleString('ca')} xips`,
      ].filter(Boolean).join(" · ");
    }
    coverage.setSources(paths);
    if (paths.origins) markers.loadOrigins(() => request(paths.origins));
  }

  function fitCoverage() {
    if (!coverageBounds?.isValid()) return;
    map.fitBounds(coverageBounds.pad(0.1), {maxZoom: 19, animate: false});
    historyReady = true;
  }

  let availableImagery;
  async function configureImagery() {
    availableImagery ??= location.pathname === '/review'
      ? request(`/api/control/review-imagery/${encodeURIComponent(workspaceId())}`).catch(() => ({}))
      : {};
    const {
      local, reference_maps: referenceMaps = [],
      reference_map_warning: warning,
    } = await availableImagery;
    const descriptor = currentCollection()?.wms;
    const availableMaps = pilotReviewerId ? currentCollection()?.reference_maps || [] : referenceMaps;
    const url = descriptor?.url || descriptor?.service_url;
    const layers = descriptor?.layers || descriptor?.layer;
    const reference = availableMaps.find(entry => entry.url === url && entry.layer === layers);
    const configured = url && layers && {
      ...descriptor, url, layers,
      provider: descriptor.provider || reference?.provider,
      product: descriptor.product || reference?.product,
      year: descriptor.year || reference?.year,
      label: descriptor.label || reference?.label || [descriptor.provider, descriptor.year || descriptor.edition || descriptor.date,
        "WMS", descriptor.product || layers].filter(Boolean).join(" · "),
    };
    imagery.setSources(local, configured, availableMaps, warning);
  }

  window.addEventListener(referenceCatalogChanged, () => {
    availableImagery = undefined;
    configureImagery();
  });

  const scopeControl = document.getElementById("review-layer-scope");
  function applyLayerScope(item) {
    scopeControl.hidden = !item;
    if (!item) scopeControl.querySelector('[value="all"]').checked = true;
    const scope = scopeControl.querySelector("input:checked").value;
    if (scope === layerScope && (scope === "all" || scopedItem === item)) return;
    layerScope = scope;
    scopedItem = item;
    const linked = evidenceForCapture(item, sampleIdsFor(item));
    inEvidenceScope = scope === "all" ? () => true
      : (layer, feature) => linked(layer, feature) === (scope === "capture");
    if (selectedParcel && !inEvidenceScope("cadastral_parcels", selectedParcel)) resetSelection();
    coverage.setScope(inEvidenceScope);
  }
  scopeControl.addEventListener("change", () => render());

  map.on("layeradd", (event) => {
    if (
      event.layer === reviewDisplayGroup
      && overviewCollectionLayer
      && !overviewMap.hasLayer(overviewCollectionLayer)
    ) {
      overviewCollectionLayer.addTo(overviewMap);
    }
  });
  map.on("layerremove", (event) => {
    if (event.layer === reviewDisplayGroup && overviewCollectionLayer) {
      overviewMap.removeLayer(overviewCollectionLayer);
    }
    if (event.layer === evidenceGroups.cadastral_parcels && selectedParcel) {
      resetSelection();
      render();
    }
  });

  async function loadEvidence(item, { fitRoi = false } = {}) {
    const requestId = ++evidenceRequest;
    currentRoiBounds = null;
    for (const [layer, group] of Object.entries(evidenceGroups)) {
      if (!viewportLayers.includes(layer)) group.clearLayers();
    }
    if (!item) return;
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
    const itemLayers = evidenceLayers.filter(layer => (
      !viewportLayers.includes(layer) || layer === "masks" || layer === "detections"
        || (layer === "roi_bounds" && sampleIds.length)
    ));
    const documents = await Promise.all(itemLayers.map(async (layer) => [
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
      if (mode === null && !matchesFilters(item)) {
        applyFilters({ moveMap: true });
        return;
      }
    }
    collectionLayer?.eachLayer((layer) => {
      if (itemId(layer.feature) === itemId(item)) {
        layer.setStyle?.(reviewItemStyle(layer.feature));
      }
    });
    if (itemId(current()) === itemId(item)) {
      updateAutomaticState(metadata(item));
      renderInspectedGeometry(item);
    }
    const roiDocument = documents.find(([layer]) => layer === "roi_bounds")?.[1];
    const roiBounds = roiDocument ? L.geoJSON(roiDocument).getBounds() : null;
    let display = documents;
    if (layerScope === "others") {
      const viewport = map.getBounds().pad(0.1);
      const viewportQuery = new URLSearchParams({
        minx: Math.max(-180, viewport.getWest()), miny: Math.max(-90, viewport.getSouth()),
        maxx: Math.min(180, viewport.getEast()), maxy: Math.min(90, viewport.getNorth()),
        limit: 25000,
      });
      if (viewport.isValid() && map.getZoom() >= 5) {
        display = await Promise.all(itemLayers.filter(layer => !viewportLayers.includes(layer)).map(async layer => [
          layer, await request(workspaceApi(`/evidence/${encodeURIComponent(layer)}?${viewportQuery}`)),
        ]));
        if (requestId !== evidenceRequest) return;
      }
    }
    display.forEach(([layer, document]) => {
      if (viewportLayers.includes(layer)) return;
      (document.features || []).forEach(normalizeLegacyAutomaticGrade);
      L.geoJSON({...document, features: document.features.filter(feature => inEvidenceScope(layer, feature))}, {
        pane: "reviewEvidence", interactive: false, pmIgnore: true,
        style: (feature) => evidenceStyle(layer, feature, {maskFill, contextLine}),
        pointToLayer: (_, latlng) => L.circleMarker(latlng, {
          pane: "reviewEvidence", interactive: false,
          radius: 6, color: "#171c19", weight: 2,
          fillColor: {spatial_context: contextLine, roi_retry_seeds: "#e5a56a"}[layer] || seedFill,
          fillOpacity: 0.95,
        }),
      }).addTo(evidenceGroups[layer]);
    });
    focusCurrentLayer();
    if (roiBounds?.isValid()) currentRoiBounds = roiBounds;
    if (fitRoi && !mode && itemBounds.isValid()) {
      map.fitBounds(currentRoiBounds?.pad(0.06) || itemBounds.pad(2.5), {maxZoom: 22, animate: false});
      historyReady = true;
    }
    updateButtons();
  }

  map.on("moveend", () => {
    if (layerScope === "others") loadEvidence(current()).catch(error => setMessage(error.message));
  });

  function renderInspectedGeometry(item) {
    const inspectedMask = selectedParcel ? null : item;
    ui["selected-geometry-title"].textContent = selectedParcel ? "Parcel·la seleccionada" : "Màscara activa";
    renderMaskSummary(ui["active-mask-data"], inspectedMask, selectedParcel);
    ui["parcel-metadata"].hidden = !selectedParcel;
    renderParcelDetails(ui["parcel-facts"], selectedParcel);
    if (inspectedMask) renderMetadataDetails(ui.details, metadata(inspectedMask));
    else ui.details.replaceChildren();
    if (!ui["metadata-panel"].hidden) renderMaskEvidence(ui["mask-evidence"], inspectedMask);
    ui["selection-count"].textContent = selectionLabel();
  }

  function renderReviewCounter() {
    if (reviewPool && Number.isInteger(reviewPool.capture_count)) {
      const count = number => number.toLocaleString("ca");
      const {pending_count: pending, capture_count: total} = reviewPool;
      ui.counter.textContent = `${count(pending)} ${pending === 1 ? "pendent" : "pendents"} de ${count(total)} ${total === 1 ? "captura" : "captures"}`;
      return;
    }
    const pending = items.filter(isPending).length;
    ui.counter.textContent = current()
      ? `${position + 1} / ${items.length} · ${pending} pendents`
      : visibleGeometryProposals().length
      ? "Propostes pròpies"
      : "Sense elements";
  }

  function render({ moveMap = false, fitRoi = false } = {}) {
    const item = current();
    applyLayerScope(item);
    renderInspectedGeometry(item);
    renderReviewCounter();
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
      focusCurrentLayer();
      updateButtons();
      return loadEvidence(null);
    }
    focusCurrentLayer();
    const properties = metadata(item);
    const reviewStatus = humanReviewStatus(properties);
    ui["current-id"].textContent = properties._review_item_id;
    ui["current-id"].title = properties._review_item_id;
    const humanLabel = humanReviewLabel(properties);
    const readOnly = !actionableAssignment(item);
    ui.state.textContent = `${humanLabel.charAt(0).toUpperCase()}${humanLabel.slice(1)}${readOnly ? " · només consulta" : ""}`;
    ui.state.className = `state${
      reviewStatus === "removed"
        ? " is-removed"
        : reviewStatus === "accepted"
        ? " is-accepted"
        : reviewStatus === "edited" || reviewStatus === "manual"
        ? " is-edited"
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
    const bounds = L.geoJSON(item).getBounds();
    if (moveMap && bounds.isValid()) {
      map.panTo(bounds.getCenter(), { animate: false });
    }
    updateButtons();
    return loadEvidence(item, {fitRoi}).catch(error => {
      if (fitRoi && !mode && current() === item && bounds.isValid()) {
        map.fitBounds(bounds.pad(2.5), {maxZoom: 22, animate: false});
        historyReady = true;
      }
      setMessage(error.message);
    });
  }

  function updateButtons() {
    const item = current();
    const selectedCount = selectionSize();
    const disabled = !item || selectedCount === 0 || busy || mode === "create"
      || (mode === "edit" && (cut.pending || transformHandles.dragging));
    const editing = mode === "edit";
    const creating = mode === "create";
    const authoring = canAuthorCapture();
    const singleGeometry = editingLayers.length === 1;
    const canAcceptDraft = creating && singleGeometry && !busy && !drawingDraft
      && !cut.pending && !transformHandles.dragging && (!cut.drawing || cut.selectedPart);
    const draftChanged = editing && !busy && geometryDraftChanged();
    const acceptContours = canAcceptContours();
    if (!draftChanged) dismissDraftNavigation();
    const proposalTriage = currentCollection()?.purpose === "proposal_triage";
    const geometryReady = collectionLayer && loadedCollectionId === collectionId();
    [ui.previous, ui.next].forEach((button) => {
      button.disabled = !item || mode === "create" || busy;
    });
    const assignmentDisabled = disabled || selectedItems().some(
      (selected) => !actionableAssignment(selected),
    );
    ui.accept.disabled = pausedEdit ? !canAcceptDraft : assignmentDisabled || (draftChanged && !acceptContours);
    ui.remove.disabled = ui["remove-confirm"].disabled = assignmentDisabled;
    ui["remove-cancel"].disabled = busy;
    if (!busy && removeTargets.length && (assignmentDisabled || !sameRemovalSelection())) {
      if (ui["remove-action"].contains(document.activeElement)) ui["actions-tab"].focus();
      if (editing) openGeometryPanel(ui.edit);
      else actions.close(false);
    }
    ui.doubt.disabled = assignmentDisabled || (managedReview() && selectedItems().some(
      selected => !metadata(selected)._review_rights?.doubt,
    ));
    ui.undo.disabled = !undoTarget.length || busy || mode === "create" || transformHandles.dragging;
    ui.undo.title = editing ? "Desfés l’últim canvi desat" : "Desfés l’últim canvi desat (Ctrl+Z)";
    ui.undo.querySelector("kbd").hidden = editing;
    if (editing) ui.undo.removeAttribute("aria-keyshortcuts");
    else ui.undo.setAttribute("aria-keyshortcuts", "Control+Z Meta+Z");
    ui.edit.disabled = busy || (!editing && !pausedEdit && (
      proposalTriage
      || !geometryReady
      || !map.pm
      || (managedReview() && !authoring)
      || mode === "create"
    ));
    ui.draw.hidden = managedReview();
    ui.draw.disabled = busy || proposalTriage || !geometryReady || managedReview()
      || !map.pm || !collectionId() || mode === "edit";
    pilot.sync({
      editing, busy, suspended: Boolean(pausedEdit), available: singleGeometry, pixelSize: pixelSizeM, id: itemId(item),
      pending: editing && singleGeometry && Boolean(
        item && isPending(item) && !metadata(item)._review_geometry_edited && !metadata(item)._review_manually_created
          && !ownEditedItemIds.has(itemId(item)),
      ),
      dirty: cut.drawing || draftChanged,
    });
    const canTransform = editingLayers.length > 0 && !drawingDraft && !cut.drawing && !cut.cuts.length;
    const canAdjust = singleGeometry && canTransform;
    const multiple = editing && editingLayers.length > 1;
    ui["reshape-tools"].hidden = !canTransform;
    ui["reshape-tools"].disabled = busy || !canTransform;
    ui["magic-shape"].hidden = creating;
    ui["transform-tools"].hidden = !canTransform;
    ui["transform-tools"].disabled = busy || !canAdjust;
    ui["geometry-vertices"].setAttribute("aria-pressed", String(singleGeometry && geometryInput === "vertices"));
    ui["geometry-handles"].setAttribute("aria-pressed", String(singleGeometry && geometryInput === "scale"));
    ui["geometry-handles"].disabled = !singleGeometry;
    for (const button of ui["transform-tools"].querySelectorAll("[data-transform]")) {
      button.disabled = !singleGeometry;
    }
    const canTrim = Boolean(pausedEdit) && singleGeometry && !drawingDraft;
    const canSplit = singleGeometry && !creating && !managedReview();
    ui["manual-tools"].hidden = !canAdjust && !canSplit && !creating && !multiple && !(editing && authoring);
    ui["manual-tools"].disabled = busy || multiple;
    ui["simplify-target"].hidden = !canAdjust && !multiple;
    ui["new-capture"].hidden = !editing || !authoring;
    ui["new-capture"].disabled = busy || cut.drawing || transformHandles.dragging;
    ui["duplicate-capture"].hidden = !editing || !authoring;
    ui["duplicate-capture"].disabled = busy || !canTransform || transformHandles.dragging || !current();
    ui["trim-capture"].hidden = !editing || !authoring || selectedCount !== 1;
    ui["trim-capture"].disabled = busy || !canAdjust || transformHandles.dragging;
    ui["geometry-freehand"].hidden = !creating && !(editing && authoring);
    ui["geometry-freehand"].disabled = busy || transformHandles.dragging || cut.drawing || cut.cuts.length > 0;
    ui["geometry-freehand"].querySelector("span").textContent = drawingDraft ? "Torna al contorn provisional" : "Dibuixa a mà";
    ui["geometry-freehand"].title = drawingDraft ? "Torna al contorn provisional sense acabar el dibuix"
      : "Dibuixa un contorn propi al mapa";
    ui["accept-geometry"].hidden = managedReview() && !pausedEdit && !(acceptContours && editing);
    ui["accept-geometry"].title = pausedEdit ? "Accepta la captura nova i torna a la revisió"
      : sharedPool()
      ? "Desa el contorn, accepta la captura i continua la revisió"
      : "Desa, accepta i passa a editar la captura següent";
    ui["save-geometry"].hidden = acceptContours || Boolean(pausedEdit);
    ui["geometry-save-actions"].hidden = editing && !managedReview();
    const changingGeometry = busy || transformHandles.dragging || !editingLayers.length;
    ui["undo-geometry"].disabled = changingGeometry
      || !(drawingDraft || cut.pending || geometryHistory.length > 1);
    ui["restore-geometry"].disabled = changingGeometry
      || !(drawingDraft || cut.drawing || geometryHistory.length > 1);
    const restoreLabel = creating ? "Torna al contorn inicial" : "Torna a la forma original";
    ui["restore-geometry"].title = `${restoreLabel} (Ctrl+Maj+Z)`;
    ui["split-geometry"].hidden = !canTrim && (creating || managedReview() || !(singleGeometry || multiple));
    ui["split-geometry"].disabled = busy || transformHandles.dragging || (!canTrim && !canSplit);
    ui["split-geometry"].setAttribute("aria-pressed", String(cut.drawing));
    ui["split-geometry"].querySelector("span").textContent = cut.drawing
      ? "Atura el tall" : cut.cuts.length ? "Continua tallant" : pausedEdit ? "Retalla" : "Parteix la captura";
    ui["split-geometry"].title = cut.drawing ? "Atura l’eina i conserva els talls previsualitzats"
      : "Afig vèrtexs amb clic esquerre i acaba la línia amb clic dret";
    ui["save-geometry"].disabled = ui["accept-geometry"].disabled =
      busy || !editingLayers.length || drawingDraft || cut.pending;
    if (pausedEdit) ui["accept-geometry"].disabled = !canAcceptDraft;
    ui["save-group-geometry"].hidden = !multiple || !acceptContours;
    ui["save-group-geometry"].disabled = busy || (!draftChanged && !selectedItems().some(
      item => metadata(item)._review_manually_created && isPending(item),
    ));
    ui["actions-dismiss"].disabled = busy;
    ui["actions-dismiss"].title = pausedEdit ? "Cancel·la la captura nova i torna a la revisió"
      : actions.isActive(ui["geometry-action"])
      ? "Ix de l’edició sense desar" : "Tanca l’acció";
    ui["cancel-geometry"].disabled = busy;
    ui["multi-select"].disabled = !canChangeSelection();
    ui["box-select"].disabled = !canChangeSelection();
    ui["box-zoom"].disabled = busy || mode !== null;
    ui["split-view"].disabled = busy;
    ui["goto-input"].disabled = ui["goto-submit"].disabled = busy || mode === "create";
    ui["multi-select"].setAttribute("aria-pressed", String(multiSelectMode));
    ui["box-select"].setAttribute("aria-pressed", String(boxSelectionEnabled()));
    ui["fit-current"].disabled = busy || drawingDraft || (!item && !selectedParcel && !editingLayers.length);
    ui["fit-roi"].disabled = busy || !item || Boolean(selectedParcel) || !currentRoiBounds || mode !== null;
    ui["fit-coverage"].disabled = busy || !coverageBounds?.isValid() || mode !== null;
    ui["fit-current"].setAttribute("aria-pressed", String(viewPreset === "current"));
    ui["fit-roi"].setAttribute("aria-pressed", String(viewPreset === "roi"));
    ui["box-zoom"].setAttribute("aria-pressed", String(boxZoomMode));
    ui["split-view"].setAttribute("aria-pressed", String(splitViewEnabled));
    ui["previous-view"].disabled = busy || viewHistory.length === 0 || mode !== null;
    ui.project.disabled = busy || mode !== null;
    ui.collection.disabled = busy || mode !== null;
    ui.reviewer.disabled = busy;
    ui["reviewer-menu"].disabled = busy;
    const reviewerLabel = activeReviewer ? `Revisor: ${activeReviewer.display_name}` : "Revisor";
    ui["reviewer-menu"].setAttribute("aria-label", reviewerLabel);
    ui["reviewer-menu"].title = `${reviewerLabel} · Tria o afig un revisor`;
    ui["reviewer-name"].disabled = ui["reviewer-add"].disabled =
      ui["reviewer-open"].disabled = busy;
    ui["reviewer-remove"].disabled = busy || !activeReviewer;
    const reviewFiltersDisabled = busy || creating || (editing && Boolean(item));
    ui["status-filter"].disabled = reviewFiltersDisabled;
    ui["model-filter"].disabled = reviewFiltersDisabled;
    ui["omit-model"].hidden = proposalTriage || ["all", "none"].includes(ui["model-filter"].value);
    ui["omit-model"].disabled = busy || mode !== null || !pendingForModel().length;
    ui["grade-filter"].disabled = reviewFiltersDisabled;
    [ui["work-tab"], ui["metadata-tab"]].forEach((tab) => {
      tab.disabled = busy || creating;
    });
    ui.edit.setAttribute("aria-pressed", String(editing || Boolean(pausedEdit)));
    ui["edit-label"].textContent = multiple ? "Edició múltiple"
      : editing || pausedEdit ? "Edició activa" : "Edita";
    ui["geometry-title"].textContent = creating ? "Crea una captura"
      : multiple ? `Ajusta ${editingLayers.length} captures` : "Ajusta la captura";
    ui.edit.title = pausedEdit ? "Torna a la captura en revisió"
      : editing ? "Ix del mode d’edició" : "Activa el mode d’edició";
    ui["draw-label"].textContent = managedReview() ? "Proposa nova" : "Crea nova";
    ui.draw.title = ui["draw-label"].textContent;
    syncSelectionToolState();
    updateSaveStatus();
  }

  async function withProjectContext(queue) {
    if (!member?.permissions.manage || !personalQueue()) return queue;
    const own = new Map(queue.map(feature => [itemId(feature), feature]));
    const context = await request(workspaceApi(`/collections/${encodeURIComponent(collectionId())}/items`));
    return context.features.map(feature => own.get(itemId(feature)) ?? feature);
  }

  async function loadItems(
    preferredItemId = null,
    { fitRoi = preferredItemId === null, resetHistory = preferredItemId === null, moveMap = false } = {},
  ) {
    if (selectedParcel) resetSelection();
    const loadingCollectionId = collectionId();
    loadedCollectionId = undefined;
    undoTarget = [];
    overviewOriginals = originalsRequest = null;
    updateButtons();
    setMessage();
    if (personalQueue() && !activeReviewer) {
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
    const path = `/collections/${encodeURIComponent(loadingCollectionId)}`;
    allItems = observingRound() ? (await request(workspaceApi(`${path}/items`))).features || []
      : sharedPool() && activeReviewer
      ? await loadPoolCaptures()
      : await withProjectContext((await request(workspaceApi(`${path}/${personalQueue() ? "review-queue" : "items"}`))).features || []);
    allItems.forEach(normalizeLegacyAutomaticGrade);
    await Promise.all([deriveMissingGrades(allItems), refreshUndoTarget()]);
    populateModelFilter();
    items = filteredItems();
    const preferredPosition = preferredItemId
      ? items.findIndex(item => itemId(item) === preferredItemId)
      : sharedPool() ? items.findIndex(isPoolWork) : -1;
    position = preferredPosition >= 0 ? preferredPosition : 0;
    resetSelection();
    if (resetHistory) {
      viewHistory = [];
      historyReady = false;
    }
    rebuildCollectionLayer();
    loadOverviewOriginals();
    await render({ fitRoi, moveMap });
    if (observingRound()) setMessage("Vista del Patró. No participes en aquesta ronda de revisió.");
    loadedCollectionId = loadingCollectionId;
    updateButtons();
  }

  function move(offset) {
    if (!items.length) return;
    if (sharedPool() && isPoolWork(current())) {
      const tasks = items.filter(isPoolWork);
      if (tasks.length > 1) {
        const index = (tasks.indexOf(current()) + offset + tasks.length) % tasks.length;
        selectItem(items.indexOf(tasks[index]), {moveMap: true});
        return;
      }
    }
    selectItem((position + offset + items.length) % items.length, {moveMap: true});
  }

  function nextUnselectedItemId() {
    const unselected = item => !selectedItemIds.has(itemId(item));
    return itemId(items.slice(position + 1).find(unselected) ?? items.slice(0, position).find(unselected));
  }

  async function refreshUndoTarget() {
    if (managedReview()) {
      undoTarget = [];
      return;
    }
    try {
      const {items: targets} = await request(workspaceApi(
        `/collections/${encodeURIComponent(collectionId())}/undo-target`,
      ));
      undoTarget = targets;
    } catch (error) {
      undoTarget = [];
      setMessage(error.message);
    }
  }

  function undoReview() {
    if (!undoTarget.length) return;
    const manualDraft = editingLayers.some(layer => {
      if (!geometryChanged(layer)) return false;
      const [first, ...otherTools] = geometryToolsByLayer.get(layer) || [];
      return !first?.startsWith("auto_edit:") || otherTools.some(tool => tool !== "buffer");
    });
    if (mode === "edit" && (manualDraft || cut.pending || cut.cuts.length) && geometryChangesPending()) return;
    guarded(async () => {
      const targetId = undoTarget[0].item_id;
      let document;
      try {
        document = await request(workspaceApi(
          `/collections/${encodeURIComponent(collectionId())}/items/batch/undo`,
        ), {method: "POST", body: JSON.stringify({items: undoTarget, latest_only: true})});
      } catch (error) {
        if (error.status === 409) await refreshUndoTarget();
        throw error;
      }
      document.features.forEach(replaceItem);
      const restored = document.features.find(item => itemId(item) === targetId);
      if (restored) {
        for (const key of ["status", "model", "grade"]) {
          const filter = ui[`${key}-filter`];
          if (!matchesFilters(restored, {status: "all", model: "all", grade: "all", [key]: filter.value})) {
            filter.value = "all";
          }
        }
      }
      await refreshUndoTarget();
      pilot.skip(targetId);
      selectedItemIds.clear();
      applyFilters({preferredItemId: targetId, moveMap: true});
      if (mode === "edit" && actions.isActive(ui["remove-action"])) openGeometryPanel(ui.edit);
      if (location.pathname === "/review") window.SalabretFlow.refresh();
    }, "Desfent l’últim canvi…");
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
    selectItem(targetPosition, {moveMap: true});
  }

  async function applySubmittedQueue(document, activeId, {advanceEdit = false} = {}) {
    try {
      await loadWorkflowSummary();
      allItems = sharedPool() ? await loadPoolCaptures(document.features) : await withProjectContext(document.features || []);
    } catch (error) {
      if (sharedPool() && mode === "edit") stopGeometryEdit();
      throw error;
    }
    allItems.forEach(normalizeLegacyAutomaticGrade);
    await deriveMissingGrades(allItems);
    populateModelFilter();
    selectedItemIds.clear();
    allItems = deferred.order(allItems, itemId, isPending);
    const next = sharedPool() && allItems.find(item => isPoolWork(item) && matchesFilters(item));
    const continueEditing = advanceEdit && Boolean(next && itemId(next) !== activeId);
    if (sharedPool() && mode === "edit" && !continueEditing) {
      if (actions.isActive(ui["remove-action"])) actions.close(false);
      stopGeometryEdit();
    }
    applyFilters({
      preferredItemId: next ? itemId(next) : sharedPool() ? activeId : null,
      fallbackPosition: position, moveMap: true,
    });
    if (continueEditing && actions.isActive(ui["remove-action"])) openGeometryPanel(ui.edit);
    if (!sharedPool() && itemId(current()) === activeId && items.length > 1) move(1);
    return continueEditing;
  }

  async function mutate(action, payload = {}, targets = selectedItems()) {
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
              version: metadata(item)._review_version,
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
      await applySubmittedQueue(document, activeId, {advanceEdit: mode === "edit"});
      return;
    }
    const activeId = itemId(current());
    const editing = mode === "edit";
    const nextId = editing ? nextUnselectedItemId() : null;
    const activeRemainsVisible = current() && matchesFilters(current());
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
    await refreshUndoTarget();
    const updatedActive = allItems.find((item) => itemId(item) === activeId);
    const remainsVisible = updatedActive
      ? matchesFilters(updatedActive)
      : activeRemainsVisible;
    selectedItemIds.clear();
    applyFilters({
      preferredItemId: editing ? nextId || activeId : null,
      fallbackPosition: !editing && remainsVisible ? position + 1 : position,
      moveMap: true,
    });
    if (editing && actions.isActive(ui["remove-action"])) openGeometryPanel(ui.edit);
    if (location.pathname === "/review") window.SalabretFlow.refresh();
  }

  async function guarded(operation, busyLabel = null) {
    try {
      setMessage();
      if (busyLabel) setBusy(true, busyLabel);
      await operation();
      if (busyLabel) setBusy(false);
    } catch (error) {
      if (/version conflict/i.test(error.message)) {
        const activeId = itemId(current());
        setBusy(true, "Recarregant la revisió…");
        try {
          if (mode === "edit") clearGeometryDraft();
          else stopGeometryEdit();
          await loadItems(activeId, {fitRoi: false, resetHistory: false});
          setMessage("Una de les màscares ha canviat. S’ha recarregat la revisió; torna a comprovar la selecció.");
        } catch (reloadError) {
          setMessage(reloadError.message);
        } finally {
          hideBusy();
        }
      } else {
        if (busyLabel) hideBusy();
        setMessage(error.message);
      }
    }
  }

  function syncSelectionToolState() {
    const boxEnabled = canChangeSelection() && (boxSelectionEnabled() || (mode === null && boxZoomMode));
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
      suppressSelectionClick = true;
      window.setTimeout(() => { suppressSelectionClick = false; }, 0);
      boxSelectButtonMode = false;
      if (canChangeSelection() && !(mode === "edit" && geometryChangesPending())) {
        if (selectedParcel) {
          resetSelection();
          selectedItemIds.clear();
        }
        if (mode === "edit") clearGeometryDraft();
        if (!additiveSelection(mouseEvent)) selectedItemIds.clear();
        matchedIds.forEach((selectedId) => selectedItemIds.add(selectedId));
        if (!selectedItemIds.has(itemId(current()))) {
          const firstSelected = items.findIndex((item) => selectedItemIds.has(itemId(item)));
          if (firstSelected >= 0) position = firstSelected;
          else resetSelection();
        }
        if (mode === "edit") beginSelectedEdit();
      }
    }
    clearBoxSelectionLayer();
    syncSelectionToolState();
    if (operation === "select") render();
    else updateButtons();
  }

  map.on("mousedown", (event) => {
    const mouse = event.originalEvent;
    const selecting = boxSelectionEnabled() || mouse.shiftKey;
    if (mouse.button !== 0 || !canChangeSelection()
        || (!selecting && !(mode === null && boxZoomMode))) return;
    boxSelecting = true;
    boxOperation = selecting ? "select" : "zoom";
    boxStart = event.latlng;
    boxStartPoint = map.mouseEventToContainerPoint(event.originalEvent);
    boxSelectionLayer = L.rectangle([boxStart, boxStart], {
      color: boxOperation === "zoom" ? "#525d66" : selectionColor,
      weight: 1.5,
      dashArray: "5 4",
      fillColor: boxOperation === "zoom" ? "#525d66" : selectionColor,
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

  function returnToIndividual(event) {
    if (mode !== "edit" || editingLayers.length < 2 || event.ctrlKey || event.metaKey || event.shiftKey) {
      return false;
    }
    if (geometryChangesPending()) return true;
    multiSelectMode = boxSelectButtonMode = false;
    selectItem(position);
    return true;
  }

  map.on("click", (event) => {
    if (canChangeSelection() && !suppressSelectionClick) returnToIndividual(event.originalEvent);
  });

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
  const mapShell = document.querySelector(".map-shell");
  const contextPanel = document.getElementById("review-context");
  const availableMapWidth = () => mapShell.clientWidth - mapSplit.bar.offsetWidth;
  const mapSplit = splitter({
    panel: contextPanel,
    label: "Ajusta l’amplada dels mapes de context i detall",
    side: 1,
    key: "salabret:review-context-width",
    preferred: () => availableMapWidth() * 0.45,
    limits: () => {
      const available = availableMapWidth();
      const minimum = Math.min(260, Math.floor(available / 3));
      return [minimum, available - minimum];
    },
    apply: width => mapShell.style.setProperty("--context-width", `${width}px`),
  });
  mapSplit.bar.id = "review-map-splitter";
  contextPanel.after(mapSplit.bar);
  function layoutMapSplit() {
    if (mapSplit.bar.offsetWidth) mapSplit.layout();
  }

  const mapSizes = new ResizeObserver(entries => {
    if (entries.some(({target}) => target === mapShell)) layoutMapSplit();
    map.invalidateSize({ debounceMoveend: true });
    if (splitViewEnabled) overviewMap.invalidateSize({ debounceMoveend: true });
  });
  mapSizes.observe(mapShell);
  mapSizes.observe(map.getContainer());
  mapSizes.observe(overviewMap.getContainer());

  const mapActions = document.querySelector(".map-actions");
  const actionBars = [...mapActions.querySelectorAll("nav")];
  function fitMapActions() {
    mapActions.classList.remove("compact");
    mapActions.classList.add("measuring");
    const gap = parseFloat(getComputedStyle(mapActions).columnGap);
    const width = actionBars.reduce((total, bar) => total + bar.getBoundingClientRect().width, gap);
    mapActions.classList.remove("measuring");
    mapActions.classList.toggle("compact", width > mapActions.clientWidth);
  }
  new ResizeObserver(fitMapActions).observe(mapActions.parentElement);
  new MutationObserver(fitMapActions).observe(mapActions, {
    childList: true, characterData: true, subtree: true,
  });
  document.fonts?.ready.then(fitMapActions);
  new ResizeObserver(() => mapActions.parentElement.style.setProperty(
    "--map-actions-height", `${mapActions.offsetHeight}px`,
  )).observe(mapActions);

  ui["split-view"].addEventListener("click", () => {
    const {lat, lng, zoom} = viewSnapshot();
    splitViewEnabled = !splitViewEnabled;
    mapShell.classList.toggle("split-view", splitViewEnabled);
    contextPanel.hidden = !splitViewEnabled;
    rebuildOverviewCollectionLayer();
    loadOverviewOriginals();
    layoutMapSplit();
    window.requestAnimationFrame(() => {
      const keepHistory = historyReady;
      historyReady = false;
      applyingViewPreset = resizingSplit = true;
      try {
        map.invalidateSize({ pan: false });
        if (splitViewEnabled) overviewMap.invalidateSize({ pan: false });
        map.setView([lat, lng], zoom, { animate: false });
      } finally {
        historyReady = keepHistory;
        applyingViewPreset = resizingSplit = false;
      }
      syncComparisonFromDetail();
      scheduleComparisonFrame();
      imagery.setSplit(splitViewEnabled);
      coverage.setSplit(splitViewEnabled);
    });
    updateButtons();
  });
  ui["overview-scale"].addEventListener("change", () => {
    overviewZoomOffset = Math.log2(Number(ui["overview-scale"].value));
    syncComparisonFromDetail();
  });

  ui.previous.addEventListener("click", () => move(-1));
  ui.next.addEventListener("click", () => move(1));
  const decisionMessages = {
    accept: "Desant l’acceptació al GeoPackage…",
    remove: "Desant el descart al GeoPackage…",
    "follow-up": "Desant el seguiment pendent…",
  };
  function decide(action, details = {}, targets = selectedItems()) {
    if (action === "accept" && (pausedEdit || (mode === "edit" && canAcceptContours()))) {
      saveGeometry({advance: true});
    } else {
      guarded(() => mutate(action, details, targets), decisionMessages[action]);
    }
  }
  ui.accept.addEventListener("click", () => decide("accept"));
  ui.undo.addEventListener("click", undoReview);
  ui.remove.addEventListener("click", () => {
    if (ui.remove.disabled || !selectionSize()) return;
    if (actions.isActive(ui["remove-action"]) && !ui["actions-panel"].hidden) {
      actions.close();
      return;
    }
    ui["remove-form"].reset();
    ui["remove-other-field"].hidden = ui["remove-other-text"].disabled = true;
    ui["remove-error"].textContent = "";
    const targets = selectedItems();
    ui["remove-target"].textContent = targets.length === 1
      ? itemId(targets[0])
      : `${targets.length} captures seleccionades`;
    ui["remove-geometry-note"].hidden = mode !== "edit" || !geometryDraftChanged();
    actions.open(ui["remove-action"], ui.remove, {
      focus: ui["remove-form"].querySelector('input[name="removal-reason"]:checked'),
      onEscape: () => busy,
      onClose(explicit) {
        removeTargets = [];
        if (explicit && mode === "edit") openGeometryPanel(ui.edit);
      },
    });
    removeTargets = targets;
  });
  ui["remove-form"].addEventListener("change", event => {
    if (event.target.name !== "removal-reason") return;
    const enabled = ui["remove-other-toggle"].checked;
    ui["remove-other-field"].hidden = ui["remove-other-text"].disabled = !enabled;
    ui["remove-error"].textContent = "";
    if (enabled) ui["remove-other-text"].focus();
    else ui["remove-other-text"].value = "";
  });
  ui["remove-cancel"].addEventListener("click", () => {
    actions.close();
  });
  ui["remove-form"].addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.defaultPrevented || event.isComposing
        || event.ctrlKey || event.metaKey || event.altKey || event.target.closest("button")) return;
    event.preventDefault();
    if (!event.repeat && !ui["remove-confirm"].disabled) {
      ui["remove-form"].requestSubmit(ui["remove-confirm"]);
    }
  });
  ui["remove-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    if (!removeTargets.length || ui.remove.disabled || !sameRemovalSelection()) return;
    const reason = new FormData(ui["remove-form"]).get("removal-reason");
    if (!reason) return;
    const otherReason = ui["remove-other-text"].value.trim();
    if (reason === "other" && !otherReason) {
      ui["remove-error"].textContent = "Descriu l’altre motiu.";
      ui["remove-other-text"].focus();
      return;
    }
    const targets = removeTargets;
    if (mode !== "edit") actions.close();
    decide("remove", {reason: reason === "other" ? `other: ${otherReason}` : reason}, targets);
  });
  ui["omit-model"].addEventListener("click", () => {
    const count = pendingForModel().length;
    if (!count) return;
    const model = reviewModelLabel(ui["model-filter"].value);
    ui["omit-model-description"].textContent = `Es descartaran ${count} màscares pendents generades només per ${model}, també si queden fora dels filtres de revisió o confiança. Les decisions ja preses es mantenen.`;
    ui["omit-model-dialog"].returnValue = "";
    ui["omit-model-dialog"].showModal();
  });
  ui["omit-model-dialog"].addEventListener("close", () => {
    if (ui["omit-model-dialog"].returnValue !== "omit") return;
    guarded(
      () => mutate("remove", { reason: "model_omitted" }, pendingForModel()),
      "Desant els descarts del model…",
    );
  });
  ui.doubt.addEventListener("click", () => {
    ui["doubt-note"].value = "";
    const description = sharedPool()
      ? "La captura continuarà assignada a tu. Podràs resoldre el dubte des del filtre «Amb dubtes»."
      : distributedReview()
      ? "La captura continuarà assignada a tu. Podràs resoldre el dubte des del filtre «Marcades com a dubte»."
      : managedReview()
      ? "El dubte es desa dins de la teua revisió i el podràs consultar amb el filtre corresponent."
      : mode === "edit" && geometryDraftChanged()
      ? "Es desarà el dubte sobre el contorn vigent. Els canvis provisionals es descartaran."
      : "La màscara continuarà pendent i no entrarà en exports de treball revisat.";
    ui["doubt-description"].textContent = sharedPool() && mode === "edit" && geometryDraftChanged()
      ? `${description} Els canvis provisionals del contorn es descartaran.`
      : description;
    ui["doubt-dialog"].returnValue = "";
    ui["doubt-dialog"].showModal();
  });
  ui["doubt-dialog"].addEventListener("close", () => {
    const category = ui["doubt-dialog"].returnValue;
    if (!category) return;
    decide("follow-up", {category, note: ui["doubt-note"].value});
  });

  function clearGeometryDraft() {
    copies.cancel();
    dismissDraftNavigation();
    if (parkedGeometryStep) forgetGeometryDraft();
    if (drawingDraft) map.pm.disableDraw("Polygon");
    drawingDraft = false;
    cut.clear();
    pauseGeometryInput();
    for (const layer of editingLayers) {
      layer.off(vertexEvents, recordVertexEdit);
      if (mode === "create") map.removeLayer(layer);
    }
    editingLayers = [];
    draftReference = null;
    geometryHistory.length = 0;
    simplifyBase = undefined;
    originalGeometryById.clear();
    geometryToolsByLayer.clear();
    setNotice("shape-preview");
    setNotice("geometry-feedback");
  }

  function stopGeometryEdit() {
    clearGeometryDraft();
    pausedEdit = null;
    mode = null;
    if (actions.isActive(ui["geometry-action"])) actions.close(false);
  }

  function cancelGeometry() {
    if (!mode) return;
    if (pausedEdit) {
      resumePausedEdit();
      return;
    }
    const wasEditing = mode === "edit";
    stopGeometryEdit();
    setMessage();
    if (wasEditing) rebuildCollectionLayer();
    render();
  }

  function showGeometryHint() {
    ui["geometry-hint"].textContent = drawingDraft
      ? "Marca els vèrtexs al mapa i tanca el polígon per previsualitzar-lo."
      : cut.drawing && cut.pending ? "Afig vèrtexs amb el clic esquerre i acaba la línia amb el clic dret."
      : cut.drawing ? "Tria una peça o comença la línia fora del contorn. Acaba amb el clic dret."
      : cut.cuts.length ? (pausedEdit ? "Tria la peça que vols conservar." : "Revisa les peces abans de desar els talls.")
      : editingLayers.length > 1 ? "Una decisió per a tot el grup. Fes clic en una captura per editar-la sola; les altres pendents van al final de la cua."
      : "";
  }

  function pauseGeometryInput() {
    transformHandles.hide();
    editingLayers.forEach(layer => layer.pm.disable());
  }

  function resumeGeometryInput() {
    if (editingLayers.length !== 1 || drawingDraft || cut.drawing || cut.cuts.length) return;
    const [layer] = editingLayers;
    if (geometryInput === "scale") {
      transformHandles.show(layer);
    } else if (geometryInput === "vertices") {
      layer.pm.enable(geometryOptions);
      transformHandles.show(layer, {onlyCenter: true});
    }
  }

  function rememberTransformation() {
    if (mode !== "edit") return;
    preferredTransformation = geometryInput;
    try {
      if (geometryInput) window.localStorage.setItem(transformationPreference, geometryInput);
      else window.localStorage.removeItem(transformationPreference);
    } catch { /* The preference still applies in this tab. */ }
  }

  function openGeometryPanel(trigger) {
    actions.open(ui["geometry-action"], trigger, {
      onClose: explicit => { if (explicit && !busy) cancelGeometry(); },
      onEscape: () => busy || dismissDraftNavigation() || cancelDrawing(),
    });
  }

  function geometryPreviewRequest(geometry, operation, options = {}) {
    return request(workspaceApi(`/collections/${encodeURIComponent(collectionId())}/geometry-preview`), {
      method: "POST",
      body: JSON.stringify({geometry, operation, ...options}),
    });
  }

  function setVertexRange(minimum, maximum, preferred) {
    const value = Number.isFinite(preferred) ? preferred : maximum;
    const min = Math.min(minimum, value);
    for (const control of [ui["vertex-slider"], ui["vertex-limit"]]) {
      control.min = min;
      control.max = Math.max(maximum, value);
      control.value = value;
    }
    ui["vertex-minimum"].textContent = min;
  }

  function setLayerGeometry(layer, geometry, orientation) {
    const depth = geometry.type === "MultiPolygon" ? 2 : 1;
    layer.setLatLngs(L.GeoJSON.coordsToLatLngs(geometry.coordinates, depth));
    transformHandles.setOrientation(layer, orientation);
  }

  function resetSimplification(base = editingLayers[0]?.toGeoJSON(false).geometry, preferred) {
    if (editingLayers.length !== 1) return;
    simplifyBase = base;
    const polygons = base.type === "MultiPolygon" ? base.coordinates : [base.coordinates];
    const rings = polygons.flat();
    const vertices = rings.reduce((total, ring) => total + ring.length - 1, 0);
    setVertexRange(rings.length * 3, vertices, preferred);
    geometryPreviewRequest(base, "limits").then(({minimum_vertices, vertices}) => {
      if (simplifyBase === base) setVertexRange(minimum_vertices, vertices, ui["vertex-limit"].valueAsNumber);
    }).catch(() => { /* Keep the topology-based bounds if the exact limits cannot be read. */ });
  }

  function recordGeometryTool(layer, tool) {
    if (!layer || !tool || tool.length > 80) return;
    const tools = geometryToolsByLayer.get(layer) || [];
    if (tools.length < 256) tools.push(tool);
    geometryToolsByLayer.set(layer, tools);
  }

  function rememberGeometryStep({coalesce = false} = {}) {
    if (!editingLayers.length) return;
    const layers = editingLayers.map(layer => ({
      geometry: JSON.stringify(layer.toGeoJSON(false).geometry),
      tools: [...(geometryToolsByLayer.get(layer) || [])],
      orientation: transformHandles.orientation(layer),
    }));
    const previous = geometryHistory.at(-1);
    const cutPreview = cut.snapshot();
    if (previous && previous.cutPreview.cuts === cutPreview.cuts
        && layers.every(({geometry}, index) => geometry === previous.layers[index].geometry)) return;
    setNotice("shape-preview");
    const step = {layers, cutPreview, simplifyBase, vertexLimit: ui["vertex-limit"].valueAsNumber};
    if (coalesce && geometryHistory.length > 1) geometryHistory[geometryHistory.length - 1] = step;
    else geometryHistory.push(step);
  }

  function showGeometryStep(step, feedback) {
    pauseGeometryInput();
    editingLayers.forEach((layer, index) => {
      const {geometry, tools, orientation} = step.layers[index];
      setLayerGeometry(layer, JSON.parse(geometry), orientation);
      geometryToolsByLayer.set(layer, [...tools]);
    });
    cut.restore(editingLayers[0], step.cutPreview);
    resetSimplification(step.simplifyBase, step.vertexLimit);
    resumeGeometryInput();
    setMessage();
    setNotice("shape-preview");
    setNotice("geometry-feedback", feedback);
    showGeometryHint();
    updateButtons();
  }

  function recordVertexEdit(event) {
    const operation = {
      "pm:markerdragend": "move_vertex",
      "pm:vertexadded": "add_vertex",
      "pm:vertexremoved": "remove_vertex",
    }[event.type];
    recordGeometryTool(event.target, operation);
    transformHandles.refresh(event.target);
    resetSimplification();
    rememberGeometryStep();
    updateButtons();
  }

  async function previewGeometry(operation, options = {}, {preset = false, tool = operation} = {}) {
    if (busy || drawingDraft || cut.drawing || cut.cuts.length || transformHandles.dragging
        || !editingLayers.length || (editingLayers.length > 1 && operation !== "auto_edit")) return;
    const before = editingLayers.map(layer => layer.toGeoJSON(false).geometry);
    const multiple = before.length > 1;
    setNotice("shape-preview");
    setNotice("geometry-feedback");
    setBusy(true, multiple ? "Calculant els contorns…" : "Calculant el contorn…");
    pauseGeometryInput();
    try {
      const base = operation === "simplify" ? simplifyBase || before[0] : before[0];
      const previews = multiple
        ? await request(workspaceApi(`/collections/${encodeURIComponent(collectionId())}/geometry-preview/batch`), {
          method: "POST",
          body: JSON.stringify({
            ...options,
            items: before.map((geometry, index) => ({geometry, item_id: itemId(editingLayers[index].feature)})),
          }),
        })
        : [await geometryPreviewRequest(base, operation, options)];
      let changed = false;
      previews.forEach(({geometry, shape_id}, index) => {
        if (JSON.stringify(geometry) === JSON.stringify(before[index])) return;
        const layer = editingLayers[index];
        setLayerGeometry(layer, geometry);
        changed = true;
        const matchedShape = shape_id && (tool === "auto_edit" || tool === "auto_shape");
        recordGeometryTool(layer, matchedShape ? `${tool}:${shape_id}` : tool);
        if (operation === "auto_edit" && options.pixels) recordGeometryTool(layer, "buffer");
      });
      const pixels = operation === "auto_edit" ? options.pixels : 0;
      const margin = pixels ? ` ${pixels < 0 ? "−" : "+"} ${Math.abs(pixels)} px` : "";
      const [{vertices, shape_label}] = previews;
      if (preset && !multiple) {
        const slider = ui["vertex-slider"];
        setVertexRange(Number(slider.min), Number(slider.max), vertices);
      } else if (operation === "simplify") {
        ui["vertex-slider"].value = ui["vertex-limit"].value = vertices;
      } else {
        resetSimplification();
      }
      if (changed) rememberGeometryStep();
      const label = multiple && tool === "auto_shape" ? "Forma màgica" : shape_label;
      if (label) setNotice("shape-preview", `${label}${margin}${multiple ? ` · ${before.length} captures` : ""}`);
    } catch (error) {
      if (operation === "simplify") {
        const [original] = before;
        const rings = original.type === "MultiPolygon" ? original.coordinates.flat() : original.coordinates;
        const vertices = rings.reduce((total, ring) => total + ring.length - 1, 0);
        ui["vertex-slider"].value = ui["vertex-limit"].value = vertices;
      }
      setNotice("geometry-feedback", error.message);
    } finally {
      resumeGeometryInput();
      hideBusy();
    }
  }

  ui["geometry-tools"].addEventListener("submit", (event) => {
    event.preventDefault();
    if (document.activeElement === ui["vertex-limit"]) simplify();
  });
  function simplify() {
    const limit = ui["vertex-limit"];
    if (limit.reportValidity()) previewGeometry("simplify", {maximum_vertices: limit.valueAsNumber});
  }
  ui["vertex-slider"].addEventListener("input", () => {
    ui["vertex-limit"].value = ui["vertex-slider"].value;
  });
  ui["vertex-slider"].addEventListener("change", simplify);
  ui["vertex-limit"].addEventListener("change", simplify);
  function chooseGeometryShape(operation, label, {preset = false} = {}) {
    const margin = ui["geometry-pilot-pixels"];
    if (!margin.disabled && !margin.reportValidity()) return;
    if (mode === "edit") pilot.remember(operation, label);
    return previewGeometry("auto_edit", {
      shape_operation: operation,
      pixels: margin.disabled ? 0 : margin.valueAsNumber,
    }, {preset, tool: operation});
  }
  ui["magic-shape"].addEventListener("click", () => {
    chooseGeometryShape("auto_shape", ui["magic-shape"].textContent.trim(), {preset: true});
  });
  const loadPresets = geometryPresets(
    ui["reshape-tools"], (id, label) => chooseGeometryShape(id, label, {preset: true}),
  );
  const refreshPresets = () => loadPresets(
    () => request(workspaceApi("/geometry-shapes?automatic_only=true")),
  ).then(updateButtons);
  ui["reshape-tools"].querySelectorAll("[data-hull]").forEach(button => {
    button.addEventListener("click", () => chooseGeometryShape(button.dataset.hull, button.getAttribute("aria-label")));
  });
  ui["transform-tools"].querySelectorAll("[data-transform]").forEach(button => {
    button.addEventListener("click", () => previewGeometry(button.dataset.transform));
  });
  for (const [id, input] of [
    ["geometry-vertices", "vertices"], ["geometry-handles", "scale"],
  ]) {
    ui[id].addEventListener("click", () => {
      pauseGeometryInput();
      geometryInput = geometryInput === input ? null : input;
      rememberTransformation();
      resumeGeometryInput();
      updateButtons();
    });
  }
  const arrowOffsets = {
    ArrowLeft: L.point(-1, 0), ArrowRight: L.point(1, 0),
    ArrowUp: L.point(0, -1), ArrowDown: L.point(0, 1),
  };
  document.addEventListener("keydown", event => {
    const offset = arrowOffsets[event.key];
    if (!offset || busy || event.ctrlKey || event.metaKey || event.altKey
        || document.querySelector("dialog[open]")
        || event.target.closest("input, textarea, select, [role=separator]")
        || event.target.isContentEditable) return;
    const translated = transformHandles.nudge(offset, simplifyBase);
    if (!translated) return;
    simplifyBase = translated;
    if (!event.repeat) recordGeometryTool(editingLayers[0], "move");
    rememberGeometryStep({coalesce: event.repeat});
    updateButtons();
    event.preventDefault();
    event.stopPropagation();
  }, {capture: true});

  function cancelDrawing() {
    if (copies.cancel()) return true;
    if (drawingDraft) {
      endDraftDrawing();
      return true;
    }
    if (!cut.cancelStep()) return false;
    resumeGeometryInput();
    setNotice("geometry-feedback");
    showGeometryHint();
    updateButtons();
    return true;
  }

  ui["split-geometry"].addEventListener("click", () => {
    if (cut.drawing) {
      cut.stop();
      resumeGeometryInput();
    } else {
      pauseGeometryInput();
      cut.begin(editingLayers[0]);
    }
    setNotice("geometry-feedback");
    showGeometryHint();
    updateButtons();
  });
  ui["undo-geometry"].addEventListener("click", () => {
    if (drawingDraft) {
      endDraftDrawing();
      return;
    }
    if (cut.undoVertex()) {
      showGeometryHint();
      updateButtons();
      return;
    }
    if (geometryHistory.length < 2) return;
    geometryHistory.pop();
    const step = geometryHistory.at(-1);
    const parts = step.cutPreview.parts.length;
    showGeometryStep(step, parts ? `${parts} ${pausedEdit ? "peces" : "captures"}` : "Últim canvi desfet.");
  });
  ui["restore-geometry"].addEventListener("click", () => {
    if (drawingDraft) endDraftDrawing();
    cut.stop();
    showGeometryStep(geometryHistory[0], "Contorn inicial restaurat.");
    rememberGeometryStep();
    updateButtons();
  });

  ui["cancel-geometry"].addEventListener("click", () => {
    const trigger = mode === "create" && !pausedEdit ? ui.draw : ui.edit;
    cancelGeometry();
    trigger.focus();
  });
  function geometryChanged(layer, geometry = layer.toGeoJSON(false).geometry) {
    return JSON.stringify(geometry) !== originalGeometryById.get(itemId(layer.feature));
  }

  function geometryDraftChanged() {
    return cut.pending || cut.cuts.length > 0 || transformHandles.dragging
      || editingLayers.some(layer => geometryChanged(layer));
  }

  function geometryChangesPending() {
    if (!geometryDraftChanged()) return false;
    setMessage(editingLayers.length > 1 && !managedReview()
      ? "Prem «Desa i accepta geometries» o restaura el grup abans de canviar de captura o eixir."
      : "Desa els canvis o restaura el contorn inicial abans de canviar de captura o eixir.");
    return true;
  }

  function beginSelectedEdit() {
    setMessage();
    setNotice("geometry-feedback");
    if (managedReview() && selectedItems().some(item => !actionableAssignment(item))) {
      showGeometryHint();
      return;
    }
    // History follows the order of the selection, even after deferred items move in the queue.
    const layers = new Map();
    collectionLayer.eachLayer(layer => {
      const id = itemId(layer.feature);
      if (selectedItemIds.has(id)) layers.set(id, layer);
    });
    for (const id of selectedItemIds) {
      const layer = layers.get(id);
      if (!layer) continue;
      editingLayers.push(layer);
      originalGeometryById.set(id, JSON.stringify(layer.toGeoJSON(false).geometry));
      layer.on(vertexEvents, recordVertexEdit);
    }
    resetSimplification();
    rememberGeometryStep();
    let restored = false;
    for (const layer of editingLayers) {
      const id = itemId(layer.feature);
      const draft = deferred.take(id, metadata(layer.feature)._review_version);
      if (!draft) continue;
      setLayerGeometry(layer, JSON.parse(draft.geometry), draft.orientation);
      geometryToolsByLayer.set(layer, draft.tools);
      restored = true;
    }
    resumeGeometryInput();
    if (restored) {
      resetSimplification();
      rememberGeometryStep();
    }
    showGeometryHint();
  }

  function startGeometryEdit() {
    if (!map.hasLayer(reviewDisplayGroup)) layerControl.showLayer(reviewDisplayGroup);
    mode = "edit";
    boxZoomMode = false;
    geometryInput = preferredTransformation;
    beginSelectedEdit();
    openGeometryPanel(ui.edit);
    refreshPresets();
    updateButtons();
  }

  ui.edit.addEventListener("click", () => {
    if (ui.edit.disabled) return;
    if (pausedEdit) {
      resumePausedEdit();
    } else if (mode === "edit") {
      if (actions.isActive(ui["remove-action"])) openGeometryPanel(ui.edit);
      else if (!geometryChangesPending()) cancelGeometry();
    } else {
      startGeometryEdit();
    }
  });

  function saveGeometry({advance = false} = {}) {
    if (busy || drawingDraft || cut.pending || transformHandles.dragging || !editingLayers.length) return;
    const managed = managedReview();
    const nextId = advance && !sharedPool() ? nextUnselectedItemId() : undefined;
    if (mode === "create") {
      if (pausedEdit && cut.drawing && !cut.selectedPart) return;
      saveDraft(!managed || Boolean(pausedEdit), pausedEdit ? undefined : nextId);
      return;
    }
    if (cut.cuts.length) {
      saveCut(nextId);
      return;
    }
    const acceptContour = canAcceptContours();
    const groupSave = !advance && editingLayers.length > 1 && acceptContour;
    const edits = editingLayers.flatMap((layer) => {
      const layerItemId = itemId(layer.feature);
      const geometry = layer.toGeoJSON(false).geometry;
      const changed = geometryChanged(layer, geometry);
      if (!acceptContour && canPublishContour(layer.feature)) return [];
      const properties = metadata(layer.feature);
      const alreadyAccepted = properties._review_assignment_id
        ? properties._review_own_decision === "include"
        : properties._review_state === "reviewed" && properties._review_decision === "include"
          && !properties.review_follow_up;
      if (!changed && ((!advance && !groupSave) || alreadyAccepted)) return [];
      return [{
        item_id: layerItemId,
        version: properties._review_version,
        ...(managed && acceptContour ? {assignment_version: properties._review_assignment_version} : {}),
        ...(changed ? {geometry} : {}),
        geometry_tools: geometryToolsByLayer.get(layer) || [],
      }];
    });
    if (!edits.length) {
      if (nextId) selectItem(items.findIndex(item => itemId(item) === nextId), {moveMap: true});
      else setNotice("geometry-feedback", "No hi ha canvis per desar.");
      return;
    }
    guarded(async () => {
      pauseGeometryInput();
      let document;
      try {
        document = await request(
          workspaceApi(
            `/collections/${encodeURIComponent(collectionId())}/items/batch/geometry`,
          ),
          {
            method: "PUT",
            body: JSON.stringify({
              items: edits, crs: "EPSG:4326", ...(acceptContour ? {accept: true} : {}),
            }),
          },
        );
      } catch (error) {
        resumeGeometryInput();
        throw error;
      }
      const activeId = itemId(current());
      if (managed && acceptContour) {
        const continueEditing = await applySubmittedQueue(document, activeId, {advanceEdit: advance});
        setMessage(continueEditing
          ? "Contorn desat i captura acceptada. Ara edites la captura següent."
          : "Contorn desat i captura acceptada.");
      } else if (managed) {
        await loadGeometryProposals();
        if (editingLayers.length > 1) {
          for (const layer of editingLayers) {
            if (!canPublishContour(layer.feature)) {
              setLayerGeometry(layer, layer.feature.geometry);
              geometryToolsByLayer.delete(layer);
            }
          }
          geometryHistory.splice(1);
          rememberGeometryStep();
          render();
        } else {
          await loadItems(activeId, { fitRoi: false, resetHistory: false });
        }
        setMessage(distributedReview()
          ? "Contorn desat. S’aplicarà quan acceptes la captura."
          : "Proposta d’edició desada sense modificar la geometria compartida.");
      } else {
        (document.features || []).forEach(replaceItem);
        await refreshUndoTarget();
        if (nextId) selectedItemIds.clear();
        if (groupSave) multiSelectMode = boxSelectButtonMode = false;
        applyFilters({ preferredItemId: nextId ?? activeId, moveMap: true });
        if (groupSave) setNotice("geometry-feedback", "Geometries desades i acceptades. Tria una captura per editar-la sola.");
        if (actions.isActive(ui["remove-action"])) openGeometryPanel(ui.edit);
        if (location.pathname === "/review") window.SalabretFlow.refresh();
      }
    }, acceptContour ? decisionMessages.accept : "Desant la proposta geomètrica al GeoPackage…");
  }

  ui["save-geometry"].addEventListener("click", () => saveGeometry());
  ui["save-group-geometry"].addEventListener("click", () => saveGeometry());
  ui["accept-geometry"].addEventListener("click", () => saveGeometry({advance: true}));

  function saveCut(nextId) {
    const [layer] = editingLayers;
    const id = itemId(layer.feature);
    guarded(async () => {
      await request(workspaceApi(
        `/collections/${encodeURIComponent(collectionId())}/items/${encodeURIComponent(id)}/split`,
      ), {
        method: "PUT",
        body: JSON.stringify({
          version: metadata(layer.feature)._review_version,
          geometry: layer.toGeoJSON(false).geometry,
          cuts: cut.cuts, accept: true, crs: "EPSG:4326",
          geometry_tools: geometryToolsByLayer.get(layer) || [],
        }),
      });
      await loadItems(nextId ?? id, {fitRoi: false, resetHistory: false, moveMap: Boolean(nextId)});
      if (actions.isActive(ui["remove-action"])) openGeometryPanel(ui.edit);
      if (location.pathname === "/review") window.SalabretFlow.refresh();
    }, "Desant les captures del tall…");
  }

  function selectedContour() {
    return editingLayers.find(layer => itemId(layer.feature) === itemId(current()))?.toGeoJSON(false).geometry
      ?? current()?.geometry;
  }

  function addDuplicate(reference, geometry) {
    guarded(async () => {
      const copy = await request(workspaceApi(
        `/collections/${encodeURIComponent(collectionId())}/items/duplicate`,
      ), {
        method: "POST",
        body: JSON.stringify({item_id: itemId(reference), version: metadata(reference)._review_version, geometry}),
      });
      pauseGeometryInput();
      allItems.push(copy);
      items.push(copy);
      selectedItemIds.add(itemId(copy));
      multiSelectMode = boxSelectButtonMode = false;
      collectionLayer.addData(copy);
      const layer = collectionLayer.getLayers().at(-1);
      editingLayers.push(layer);
      layer.on(vertexEvents, recordVertexEdit);
      const baseline = JSON.stringify(layer.toGeoJSON(false).geometry);
      originalGeometryById.set(itemId(copy), baseline);
      // Earlier undo steps still refer to the same provisional edits on the source.
      for (const step of geometryHistory) step.layers.push({geometry: baseline, tools: []});
      parkedGeometryStep = undefined;
      markers.rebuild(collectionLayer);
      overviewOriginals = originalsRequest = null;
      loadOverviewOriginals();
      if (reviewPool) {
        reviewPool.capture_count++;
        reviewPool.pending_count++;
      }
      showGeometryHint();
      render();
      setMessage(`Còpia pendent · ${selectionLabel()}. Prem Ctrl+V per afegir-ne una altra.`);
    }, "Afegint la còpia a les pendents…");
  }

  function startCaptureDraft({
    geometry, reference = selectedParcel ? null : current(), tool = "create_rectangle", resume,
  } = {}) {
    const center = map.getCenter();
    if (mode === "edit") {
      pausedEdit = resume ?? {
        itemId: itemId(current()),
        selected: [...selectedItemIds],
        parcel: selectedParcel,
        versions: editingLayers.map(({feature}) => [itemId(feature), metadata(feature)._review_version]),
        history: geometryHistory.slice(),
        input: geometryInput,
        center: [center.lat, center.lng],
        zoom: map.getZoom(),
      };
      clearGeometryDraft();
    }
    mode = "create";
    draftReference = reference;
    if (pausedEdit) {
      rebuildCollectionLayer();
      if (!actions.isActive(ui["geometry-action"])) openGeometryPanel(ui.edit);
      else if (ui["actions-panel"].hidden) ui["actions-tab"].click();
    } else {
      openGeometryPanel(ui.draw);
      refreshPresets();
    }
    map.invalidateSize({pan: false});
    map.panTo(center, {animate: false});
    const draft = L.polygon(rectangleInView(L, map), draftStyle).addTo(map);
    if (geometry) setLayerGeometry(draft, geometry);
    draft.on(vertexEvents, recordVertexEdit);
    editingLayers = [draft];
    geometryInput = "scale";
    resumeGeometryInput();
    showGeometryHint();
    recordGeometryTool(draft, tool);
    resetSimplification();
    rememberGeometryStep();
    updateButtons();
  }

  function resumePausedEdit() {
    const saved = pausedEdit;
    clearGeometryDraft();
    pausedEdit = null;
    mode = "edit";
    geometryInput = saved.input;
    selectedParcel = saved.parcel ?? null;
    if (selectedParcel) parcelHighlight.clearLayers().addData(selectedParcel).addTo(map);
    const available = new Set(items.map(itemId));
    selectedItemIds = new Set(saved.selected.filter(id => available.has(id)));
    const index = items.findIndex(item => itemId(item) === saved.itemId);
    if (index >= 0) position = index;
    if (current() && !selectedParcel) selectedItemIds.add(itemId(current()));
    beginSelectedEdit();
    const sameTargets = saved.versions.length === editingLayers.length && editingLayers.every(
      ({feature}, index) => saved.versions[index][0] === itemId(feature)
        && saved.versions[index][1] === metadata(feature)._review_version,
    );
    if (sameTargets && saved.history.length) {
      geometryHistory.splice(0, geometryHistory.length, ...saved.history);
      showGeometryStep(geometryHistory.at(-1), "");
    }
    map.setView(saved.center, saved.zoom, {animate: false});
    render();
    return sameTargets;
  }

  ui["new-capture"].addEventListener("click", () => startCaptureDraft());
  ui["trim-capture"].addEventListener("click", () => {
    startCaptureDraft({geometry: selectedContour(), tool: "clone"});
    ui["split-geometry"].click();
  });
  ui.draw.addEventListener("click", () => {
    if (mode === "create") openGeometryPanel(ui.draw);
    else startCaptureDraft();
  });

  function endDraftDrawing() {
    drawingDraft = false;
    map.pm.disableDraw("Polygon");
    editingLayers[0].addTo(map);
    resumeGeometryInput();
    showGeometryHint();
    updateButtons();
  }

  ui["geometry-freehand"].addEventListener("click", () => {
    if (mode === "edit") startCaptureDraft();
    if (drawingDraft) {
      endDraftDrawing();
      return;
    }
    drawingDraft = true;
    pauseGeometryInput();
    map.removeLayer(editingLayers[0]);
    map.pm.enableDraw("Polygon", {...geometryOptions, pathOptions: draftStyle});
    showGeometryHint();
    updateButtons();
  });

  map.on("pm:create", event => {
    if (!drawingDraft || mode !== "create") return;
    const [draft] = editingLayers;
    draft.setLatLngs(event.layer.getLatLngs());
    transformHandles.setOrientation(draft);
    map.removeLayer(event.layer);
    recordGeometryTool(draft, "freehand");
    endDraftDrawing();
    resetSimplification();
    rememberGeometryStep();
    updateButtons();
  });

  async function saveDraft(accept, nextId) {
    await guarded(async () => {
      const geometry = cut.selectedPart ?? editingLayers[0].toGeoJSON(false).geometry;
      const reference = metadata(draftReference);
      pauseGeometryInput();
      let created;
      try {
        created = await request(workspaceApi(
          `/collections/${encodeURIComponent(collectionId())}/items/manual`,
        ), {
          method: "POST",
          body: JSON.stringify({
            geometry, accept, crs: "EPSG:4326",
            geometry_tools: geometryToolsByLayer.get(editingLayers[0]) || [],
            properties: {
              source_sample_ids: sampleIdsFor(draftReference),
              source_chip_refs: Array.isArray(reference.source_chip_refs) ? reference.source_chip_refs : [],
              created_from_review_item_id: reference._review_item_id,
              created_from_review_item_version: reference._review_version,
            },
          }),
        });
      } catch (error) {
        resumeGeometryInput();
        throw error;
      }
      if (pausedEdit) {
        let unchanged;
        try {
          await loadWorkflowSummary();
          await loadItems(pausedEdit.itemId, {fitRoi: false, resetHistory: false});
        } finally {
          unchanged = resumePausedEdit();
        }
        setMessage(unchanged
          ? "Captura nova desada i acceptada."
          : "Captura nova acceptada. La captura en revisió ha canviat i s’ha recarregat.");
        return;
      }
      stopGeometryEdit();
      if (!managedReview() && !nextId && !matchesFilters(created)) {
        for (const id of ["status-filter", "model-filter", "grade-filter"]) ui[id].value = "all";
      }
      await loadItems(
        nextId ?? (managedReview() ? reference._review_item_id : itemId(created)),
        { fitRoi: false, resetHistory: false, moveMap: Boolean(nextId) },
      );
      if (nextId && current()) startGeometryEdit();
      if (managedReview()) {
        await loadGeometryProposals();
        setMessage("Proposta de màscara nova desada per a la consolidació posterior.");
      } else if (accept && location.pathname === "/review") {
        window.SalabretFlow.refresh();
      }
    }, accept ? "Desant la captura nova al GeoPackage…" : "Desant la proposta de màscara nova…");
    if (!mode) ui.draw.focus({preventScroll: true});
  }

  ui["fit-roi"].addEventListener("click", () => {
    if (!currentRoiBounds) return;
    viewPreset = "roi";
    updateButtons();
    applyingViewPreset = true;
    try {
      map.fitBounds(currentRoiBounds.pad(0.06), { maxZoom: 22, animate: false });
    } finally {
      applyingViewPreset = false;
    }
  });
  ui["fit-coverage"].addEventListener("click", fitCoverage);

  ui["fit-current"].addEventListener("click", () => {
    const item = current();
    const bounds = L.latLngBounds();
    if (cut.selectedBounds) {
      bounds.extend(cut.selectedBounds);
    } else if (editingLayers.length) {
      editingLayers.forEach(layer => bounds.extend(layer.getBounds()));
    } else if (selectedParcel) {
      bounds.extend(parcelHighlight.getBounds());
    } else {
      collectionLayer?.eachLayer((layer) => {
        if (selectedItemIds.has(itemId(layer.feature))) bounds.extend(layer.getBounds());
      });
    }
    if (!bounds.isValid() && item) bounds.extend(L.geoJSON(item).getBounds());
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
  function showReviewerForm(visible) {
    ui["reviewer-form"].hidden = !visible;
    ui["reviewer-open"].setAttribute("aria-expanded", String(visible));
  }

  ui["reviewer-menu"].addEventListener("click", () => {
    showReviewerForm(false);
    ui["reviewer-error"].textContent = "";
    ui["reviewer-dialog"].showModal();
  });
  function confirmReviewerChange() {
    if (mode === null) return true;
    if (!window.confirm("Vols canviar de revisor i eixir de l’edició sense desar?")) return false;
    cancelGeometry();
    return true;
  }
  ui["reviewer-open"].addEventListener("click", () => {
    ui["reviewer-form"].reset();
    ui["reviewer-round-note"].hidden = currentCollection()?.review_policy !== ALL_REVIEW;
    const session = location.pathname === '/review' && window.SalabretSession?.current;
    if (session) ui['reviewer-name'].value = session.actor === 'Furtiu' ? `Furtiu · ${session.id.slice(0,8)}` : session.actor;
    ui["reviewer-error"].textContent = "";
    showReviewerForm(true);
    ui["reviewer-name"].focus();
    if (location.pathname === '/review') {
      window.SalabretFlow.people(ui.project.value).then(({names}) => {
        const registered = new Set(reviewers.map(person => person.display_name));
        document.getElementById('review-name-suggestions').replaceChildren(...names.filter(n=>!registered.has(n)).map(n=>new Option(n,n)));
      }).catch(() => {});
    }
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
    showReviewerForm(false);
    ui["reviewer-error"].textContent = "";
    ui["reviewer-open"].focus();
  });
  ui["reviewer-form"].addEventListener("submit", async (event) => {
    event.preventDefault();
    const displayName = ui["reviewer-name"].value.trim();
    if (!displayName) {
      ui["reviewer-error"].textContent = "Escriu el nom del nou revisor.";
      return;
    }
    if (!confirmReviewerChange()) return;
    await guarded(async () => {
      const created = await request(workspaceApi("/reviewers"), {
        method: "POST",
        body: JSON.stringify({
          display_name: displayName,
          enroll: currentCollection()?.review_policy === ALL_REVIEW,
          collection_id: collectionId() || null,
        }),
      });
      ui["reviewer-name"].value = "";
      await loadReviewers(created.reviewer_id);
      reviewerStore().setItem(reviewerStorageKey(), created.reviewer_id);
      await loadWorkflowSummary();
      showReviewerForm(false);
      await loadItems();
    }, "Registrant el revisor al GeoPackage…");
    if (ui["reviewer-dialog"].open && ui["reviewer-form"].hidden) ui.reviewer.focus();
  });
  ui.reviewer.addEventListener("change", () => guarded(async () => {
    if (!confirmReviewerChange()) {
      ui.reviewer.value = activeReviewer?.reviewer_id || "";
      return;
    }
    activeReviewer = reviewers.find(
      (reviewer) => reviewer.reviewer_id === ui.reviewer.value,
    ) || null;
    if (activeReviewer) {
      reviewerStore().setItem(
        reviewerStorageKey(),
        activeReviewer.reviewer_id,
      );
    } else {
      reviewerStore().removeItem(reviewerStorageKey());
    }
    await loadGeometryProposals();
    await loadItems();
  }, "Carregant la revisió…"));
  ui["reviewer-remove"].addEventListener("click", () => guarded(async () => {
    if (!activeReviewer || !confirmReviewerChange()) return;
    const reviewerId = activeReviewer.reviewer_id;
    await request(workspaceApi(`/reviewers/${encodeURIComponent(reviewerId)}`), {
      method: "DELETE",
    });
    reviewerStore().removeItem(reviewerStorageKey());
    activeReviewer = null;
    await Promise.all([loadReviewers(), refreshSaveStatus()]);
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

  ui.collection.addEventListener("change", () => guarded(async () => {
    await configureImagery();
    await loadWorkflowSummary();
    await loadItems();
  }, "Carregant la col·lecció…"));
  [ui["status-filter"], ui["model-filter"], ui["grade-filter"]].forEach((filter) => {
    filter.addEventListener("change", () => {
      const selectedId = metadata(current())._review_item_id;
      applyFilters({ preferredItemId: selectedId, moveMap: true });
      renderGeometryProposals();
    });
  });
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      tabs.forEach((candidate) => {
        const selected = candidate === tab;
        candidate.setAttribute("aria-selected", String(selected));
        candidate.tabIndex = selected ? 0 : -1;
        ui[candidate.getAttribute("aria-controls")].hidden = !selected;
      });
      if (tab === ui["metadata-tab"]) renderMaskEvidence(ui["mask-evidence"], selectedParcel ? null : current());
    });
    tab.addEventListener("keydown", (event) => {
      const available = tabs.filter(candidate => !candidate.disabled);
      const index = available.indexOf(tab);
      const next = {
        ArrowLeft: available.at(index - 1),
        ArrowRight: available[(index + 1) % available.length],
        Home: available[0],
        End: available.at(-1),
      }[event.key];
      if (!next) return;
      event.preventDefault();
      next.click();
      next.focus();
    });
  });

  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || document.querySelector('dialog[open]')) return;
    if (event.key === "Escape" && mode !== null && !busy) {
      event.preventDefault();
      if (!dismissDraftNavigation() && !cancelDrawing()) cancelGeometry();
      return;
    }
    const target = event.target;
    const typing = target.matches("input, textarea, select, [role=separator]") || target.isContentEditable;
    const zShortcut = (event.ctrlKey || event.metaKey) && !event.altKey
      && event.key.toLowerCase() === "z";
    if (zShortcut && mode !== null && (!typing || target === ui["vertex-slider"])) {
      event.preventDefault();
      const button = ui[event.shiftKey ? "restore-geometry" : "undo-geometry"];
      if (!button.disabled) button.click();
      return;
    }
    if (event.key === "Shift" && !typing && canChangeSelection()) {
      shiftPressed = true;
      updateButtons();
      return;
    }
    if (typing || busy) return;
    if (mode === "edit") copies.shortcut(event);
    if (event.defaultPrevented) return;
    if (!removeTargets.length && event.key === "Enter" && !target.closest("a, button, summary")
        && !ui.accept.disabled) {
      event.preventDefault();
      ui.accept.click();
      return;
    }
    if (event.key === "Delete" && !ui.remove.disabled) {
      event.preventDefault();
      ui.remove.click();
      return;
    }
    if (!event.ctrlKey && !event.metaKey && !event.altKey && event.key === "?" && !ui.doubt.disabled) {
      event.preventDefault();
      ui.doubt.click();
      return;
    }
    if (target.closest("#actions-panel") || mode !== null) return;
    if (zShortcut && !event.shiftKey) {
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

  updateButtons();
  guarded(async () => {
    const unified = window.location.pathname === "/review";
    const parameters = new URLSearchParams(window.location.search);
    const requestedProject = parameters.get("project");
    const requestedWorkspace = parameters.get("workspace");
    if (unified) {
      const state = await window.reviewFlowReady;
      if (!state?.review) { setMessage('No es pot obrir aquesta revisió. Torna a Eixides.'); return; }
      member = window.SalabretSession.current?.member;
      workspaceGroups = [{key:state.project, label:state.project_name, workspaces:[{workspace_id:state.workspace_id}]}];
      ui['workbench-navigation'].hidden = false;
    } else {
      const standaloneWorkspaces = await request("/api/workspaces");
      pilotReviewerId = standaloneWorkspaces[0]?.pilot_reviewer_id || "";
      member = standaloneWorkspaces[0]?.member;
      if (member) {
        const label = document.getElementById('review-identity');
        label.textContent = `${member.role_label} · ${member.name}`;
        label.title = `${label.textContent} · Accés de revisió`;
        label.hidden = false;
      }
      workspaceGroups = standaloneWorkspaces.map((workspace) => ({
        key: workspace.workspace_id,
        label: workspace.label,
        workspaces: [workspace],
      }));
      ui["project-label"].textContent = "Paquet de revisió";
    }
    ui["project-field"].hidden = unified;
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
    if (!activeWorkspace) {
      setMessage(unified
        ? "La campanya encara no té cap resultat revisable. Prepara i executa una eixida."
        : "No s’ha trobat cap paquet de revisió GPKG.");
      render();
      return;
    }
    const canonicalUrl = new URL(window.location.href);
    canonicalUrl.searchParams.set("project", ui.project.value);
    if (!unified) canonicalUrl.searchParams.delete('workspace');
    if (!unified) document.getElementById('status-project-name').textContent = activeGroup.label;
    if (pilotReviewerId) document.title = `Salabret · ${activeGroup.label}`;
    window.history.replaceState(null, "", canonicalUrl);
    await Promise.all([loadReviewers(), refreshSaveStatus()]);
    collections = (await request(workspaceApi("/collections")))
      .filter((entry) => entry.purpose === "mask_output");
    ui.collection.replaceChildren(...collections.map((entry) => {
      const option = document.createElement("option");
      option.value = entry.collection_id;
      option.textContent = entry.name;
      return option;
    }));
    ui["collection-field"].hidden = collections.length <= 1;
    await configureCoverage(unified);
    if (collections.length) {
      await configureImagery();
      await loadWorkflowSummary();
      await loadItems();
      reopenGeometryDraft();
    }
    else {
      setMessage("Aquest paquet no conté cap col·lecció de màscares.");
      render();
    }
    if (!current()) fitCoverage();
  });
})();
