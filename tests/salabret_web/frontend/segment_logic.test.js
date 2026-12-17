"use strict";

const assert = require("assert").strict;
const logic = require("../../../salabret_web/static/segment_logic.js");
const analysisLogic = require("../../../salabret_web/static/analysis_logic.js");

let failures = 0;
function test(name, callback) {
  try {
    callback();
    console.log(`ok - ${name}`);
  } catch (error) {
    failures += 1;
    console.error(`not ok - ${name}`);
    console.error(error);
  }
}

test('effective minimum follows the largest proposal chip, not a zero-shot window or device RAM', () => {
  const profiles = [{strategy:'regular_grid',size_m:80}, {strategy:'proposal_centered',maximum_size_m:320}];
  assert.deepEqual(logic.contextFootprint(32, .25, profiles), {metres:80, pixels:320, rgbBytes:307200});
  assert.deepEqual(logic.contextFootprint(128, .25, profiles), {metres:128, pixels:512, rgbBytes:786432});
  assert.equal(logic.contextFootprint(128, '', profiles), null);
});

test("workbench JavaScript parses before binding the transfer controls", () => {
  const fs = require("fs");
  require('node:child_process').execFileSync(process.execPath, ['--input-type=module','--check'], {
    input:fs.readFileSync(require.resolve("../../../salabret_web/static/segment.js")),
  });
});

test("saved imagery is described explicitly even without a matching catalog entry", () => {
  const result = logic.resourcePresentation("imagery_sources", {
    imagery_provider: "ICGC", imagery_product: "Ortofoto Territorial de Catalunya",
    imagery_year: 2024, imagery_type: "coord_1k_wms", resolution_m: 0.25,
    imagery_crs: "EPSG:25831", wms_layer: "ortofoto_25cm_color_2024",
    wms_url: "https://example.test/wms",
  });
  assert(result.title.includes("2024"));
  assert.deepEqual(Object.fromEntries(result.rows), {
    Font: "ICGC · Ortofoto Territorial de Catalunya · 2024",
    Accés: "WMS amb cache COORD_1K", Resolució: "0.25 m/px", CRS: "EPSG:25831",
    Capa: "ortofoto_25cm_color_2024", Servei: "https://example.test/wms",
  });
  assert.equal(logic.resourcePresentation("imagery_sources", {}).rows[2][1], "No indicada");
});

test("context summaries distinguish disabled context and local parcel extents", () => {
  assert.deepEqual(logic.resourcePresentation("context_sources", { context_source_type: "disabled" }).rows,
    [["Font", "Cap capa d’entorn espacial seleccionada"]]);
  const rows = Object.fromEntries(logic.resourcePresentation("context_sources", {
    context_source_type: "extent_local", context_name: "Cadastre local",
    context_path: "/data/parcelari.gpkg", context_layer: "parcels", context_id_attribute: "refcat",
  }).rows);
  assert.equal(rows.Funció, "Agrupació de llavors i extensió d’anàlisi");
  assert.equal(rows.Fitxer, "/data/parcelari.gpkg");
  assert.equal(rows.Capa, "parcels");
  assert.equal(rows.Identificador, "refcat");
});

test("seed layer discovery keeps Point and MultiPoint fields", () => {
  const fields = [
    { name: "municipality", type: "str" },
    { name: "has_pv", type: "bool" },
  ];
  const layers = [
    { name: "points", geometry: "Point", fields },
    { name: "multi", geometry: "MultiPoint", fields },
    { name: "areas", geometry: "Polygon", fields: [] },
  ];

  const selection = logic.layerSelection("seeds", layers, "multi");

  assert.equal(selection.selected, "multi");
  assert.deepEqual(selection.options.map((option) => option.value), ["", "points", "multi"]);
  assert.deepEqual(selection.layer.fields, fields);
  assert.deepEqual(
    logic.typedFieldOptions(selection.layer.fields, "municipality", "Selecciona un camp"),
    [
      { value: "", label: "Selecciona un camp" },
      { value: "municipality", label: "municipality · str" },
      { value: "has_pv", label: "has_pv · bool" },
    ],
  );
});

test("analysis duration projections validate the custom seed count", () => {
  const projection = { available: true, seconds_per_seed: 26.744 };

  assert.equal(analysisLogic.projectedDuration(projection, "100"), 2674);
  assert.equal(analysisLogic.projectedDuration(projection, ""), null);
  assert.equal(analysisLogic.projectedDuration(projection, "2.5"), null);
  assert.equal(analysisLogic.projectedDuration({ ...projection, available: false }, 100), null);
});

test("analysis durations avoid second-level precision for long projections", () => {
  assert.equal(analysisLogic.durationLabel(200), "3 min 20 s");
  assert.equal(analysisLogic.durationLabel(794587), "9 dies 4 h 43 min");
  assert.equal(analysisLogic.durationLabel(null), "Sense dades");
  assert.equal(analysisLogic.durationLabel("unknown"), "Sense dades");
});

test("context controls combine all source constraints", () => {
  const visible = (classes, source) => logic.contextControlVisible(classes, source);

  assert.equal(visible(["context-source"], "disabled"), true);
  assert.equal(visible(["context-local"], "disabled"), false);
  assert.equal(visible(["context-local", "context-layer"], "local"), true);
  assert.equal(visible(["context-remote", "context-layer"], "local"), false);
  assert.equal(visible(["context-remote", "context-layer"], "wfs"), true);
  assert.equal(visible(["context-local", "context-layer"], "wfs"), false);
  assert.equal(visible(["context-local", "context-layer"], "extent_wfs"), false);
  assert.equal(visible(["context-remote", "context-layer"], "extent_wfs"), true);
  assert.equal(visible(["context-local", "context-layer"], "extent_local"), true);
  assert.equal(visible(["context-remote", "context-layer"], "extent_local"), false);
  assert.equal(visible(["context-extent"], "extent_local"), true);
  assert.equal(visible(["context-remote", "context-layer"], "ogc_api_features"), false);
  assert.equal(visible(["context-remote", "context-ogc"], "ogc_api_features"), true);
});

test("resource snapshots match catalog values without type drift", () => {
  const current = {
    imagery_type: "wms",
    imagery_year: "2024",
    imagery_folders: ["a", "b"],
    wms_url: "https://example.test/wms",
  };

  assert.equal(logic.resourceConfigMatches(current, {
    imagery_type: "wms",
    imagery_year: 2024,
    imagery_folders: ["a", "b"],
  }), true);
  assert.equal(logic.resourceConfigMatches(current, {
    imagery_type: "wms",
    wms_url: "https://other.test/wms",
  }), false);
});

test("legacy resources may omit explicitly optional display metadata", () => {
  const current = {
    context_source_type: "extent_wfs",
    context_service_url: "https://example.test/wfs",
    context_layer: "cp:CadastralParcel",
  };
  const catalog = {
    context_source_type: "extent_wfs",
    context_name: "Cadastral parcels",
    context_service_url: "https://example.test/wfs",
    context_layer: "cp:CadastralParcel",
  };

  assert.equal(logic.resourceConfigMatches(current, catalog), false);
  assert.equal(logic.resourceConfigMatches(current, catalog, ["context_name"]), true);
  assert.equal(logic.resourceConfigMatches({
    ...current,
    context_service_url: "https://other.test/wfs",
  }, catalog, ["context_name"]), false);
});

test("project refresh keeps a selection changed while requests were pending", () => {
  const projectSlugs = ["first", "second", "third"];

  assert.equal(logic.refreshedProjectSelection({
    selectionAtStart: "first",
    currentSelection: "third",
    projectSlugs,
  }), "third");
  assert.equal(logic.refreshedProjectSelection({
    selectionAtStart: "third",
    currentSelection: "third",
    projectSlugs: ["first", "second"],
  }), null);
  assert.equal(logic.refreshedProjectSelection({
    selectionAtStart: "first",
    currentSelection: "first",
    requestedSelection: "second",
    projectSlugs,
  }), "second");
  assert.equal(logic.refreshedProjectSelection({
    selectionAtStart: "first",
    currentSelection: "first",
    projectSlugs,
    creating: true,
  }), null);
});

test("job polling refreshes the catalog only after a terminal transition", () => {
  assert.equal(logic.completedJobTransition(
    [{ job_id: "one", state: "queued" }],
    [{ job_id: "one", state: "running" }],
  ), false);
  assert.equal(logic.completedJobTransition(
    [{ job_id: "one", state: "running" }],
    [{ job_id: "one", state: "succeeded" }],
  ), true);
  assert.equal(logic.completedJobTransition(
    [],
    [{ job_id: "one", state: "succeeded" }],
  ), false);
});

test("terminal executions are read-only while incomplete outputs are recoverable", () => {
  ["completed", "prepared", "reviewable", "stale"].forEach((state) => {
    assert.equal(logic.isReadOnlyExecution({ state }), true);
  });
  [null, "configured", "incomplete", "invalid"].forEach((state) => {
    assert.equal(logic.isReadOnlyExecution(state && { state }), false);
  });
});

test("model input notes derive native pixels and resize from configured GSD", () => {
  const regular = logic.modelInputDescription({
    crop_profile: { strategy: "regular_grid", size_m: 80, overlap_m: 32 },
    input_preprocessing: { mode: "square_resize", size_parameter: "image_size_px" },
    defaults: { image_size_px: 640 },
  }, 0.3, { image_size_px: 640 });
  assert.match(regular, /Font configurada: 0,3 m\/px/);
  assert.match(regular, /80 m = 267 × 267 px/);
  assert.match(regular, /entrada del model 640 × 640 px/);
  assert.match(regular, /ampliació ×2,4/);

  const proposal = logic.modelInputDescription({
    crop_profile: {
      strategy: "proposal_centered",
      minimum_size_m: 96,
      maximum_size_m: 192,
      padding_m: 16,
    },
    input_preprocessing: {
      mode: "short_long_resize",
      shortest_edge_parameter: "shortest_edge_px",
      longest_edge_parameter: "longest_edge_px",
    },
    defaults: { shortest_edge_px: 512, longest_edge_px: 768 },
  }, 0.3);
  assert.match(proposal, /320-640 px per costat/);
  assert.match(proposal, /pot créixer per incloure propostes majors/);
  assert.match(proposal, /512 × 512 px.*màxim 768 px/);
  assert.match(proposal, /ampliació fins a ×1,6 o reducció fins a ×1,25/);
  assert.match(proposal, /proposta major.*pot requerir reducció/);
  assert.doesNotMatch(proposal, /0,25 m\/px/);
});

test("execution register control exposes matching open and closed labels", () => {
  assert.deepEqual(logic.logToggleState(false), {
    expanded: false,
    label: "Mostra el registre d’execució",
  });
  assert.deepEqual(logic.logToggleState(true), {
    expanded: true,
    label: "Oculta el registre d’execució",
  });
});

test("execution estimate leaves the total unavailable without comparable history", () => {
  const presentation = logic.executionEstimatePresentation({
    status: "unavailable_no_comparable_runs",
    selected_seed_count: 19289,
    comparable_run_count: 0,
    estimated_duration_s: null,
    remote_pacing: { status: "not_applicable" },
  });

  assert.equal(presentation.history.title, "Durada total no disponible");
  assert.equal(presentation.history.value, "Sense historial comparable");
  assert.match(presentation.history.detail, /No hi ha execucions comparables/);
  assert.equal(presentation.remotePacing, null);
});

test("cold WFS pacing budget does not become a total without history", () => {
  const presentation = logic.executionEstimatePresentation({
    status: "unavailable_no_comparable_runs",
    selected_seed_count: 19289,
    comparable_run_count: 0,
    estimated_duration_s: null,
    remote_pacing: {
      status: "available",
      maximum_base_pacing_s: 19289,
      services: [{ service: "parcel_wfs", request_count_ceiling: 19289 }],
    },
  });

  assert.equal(presentation.history.title, "Durada total no disponible");
  assert.equal(presentation.remotePacing.value, "5 h 21 min 29 s");
  assert.match(presentation.remotePacing.detail, /Cache freda/);
  assert.match(presentation.remotePacing.detail, /sostre de pauses base/);
});

test("execution estimate formats historical projection separately from WFS pacing", () => {
  const presentation = logic.executionEstimatePresentation({
    status: "available",
    selected_seed_count: 25,
    comparable_run_count: 3,
    estimated_duration_s: 3661,
    estimated_duration_range_s: { minimum: 1800, maximum: 7200 },
    remote_pacing: {
      status: "available",
      maximum_base_pacing_s: 90,
      cache_assumption: "cold",
      pacing_ceiling_only: true,
      services: [
        { service: "parcel_wfs", request_count_ceiling: 25 },
        { service: "imagery_wms", request_count_ceiling: 5 },
      ],
    },
  });

  assert.deepEqual(presentation.history, {
    tone: "history",
    title: "Projecció total històrica",
    value: "1 h 1 min 1 s",
    detail: "3 execucions comparables · rang observat projectat: 30 min - 2 h · 25 llavors seleccionades",
  });
  assert.equal(presentation.remotePacing.title, "Pressupost màxim de pauses WFS");
  assert.equal(presentation.remotePacing.value, "1 min 30 s");
  assert.match(presentation.remotePacing.detail, /no una estimació del temps total/);
  assert.match(presentation.remotePacing.detail, /fins a 30 peticions remotes/);
});

test("run operators trim names and reject blanks and duplicates", () => {
  assert.deepEqual(logic.normalizeOperators([" first ", "second"]), ["first", "second"]);
  assert.throws(() => logic.normalizeOperators(["first", " first "]), /ja figura/);
  assert.throws(() => logic.normalizeOperators([" "]), /no pot estar buit/);
  assert.deepEqual(logic.normalizeOperators([]), []);
});

test("hardware byte values use binary human-readable units", () => {
  assert.equal(logic.byteSize(16 * 1024 ** 3), "16 GiB");
  assert.equal(logic.byteSize(1536), "1,5 KiB");
});

test("GUI saves strip only per-model vocabulary overrides", () => {
  assert.deepEqual(logic.stripModelVocabulary({
    groundingdino: {
      box_threshold: 0.31,
      vocabulary: { positive_labels: ["old override"] },
    },
    yoloworld: { image_size_px: 640 },
  }), {
    groundingdino: { box_threshold: 0.31 },
    yoloworld: { image_size_px: 640 },
  });
});

if (failures) process.exitCode = 1;
