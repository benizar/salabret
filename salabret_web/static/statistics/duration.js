import {byId} from '../panels/dom.js';
import {number} from './widgets.js';

/** Bind extrapolation only to the current measured run. */
export function durationProjectionPanel(analysisLogic) {
  let activeDurationProjection = null;
  const panel = byId("duration-projection-panel");
  const durationProjectionStatus = byId("duration-projection-status");
  const durationProjectionMethod = byId("duration-projection-method");
  const durationProjectionPresets = byId("duration-projection-presets");
  const durationProjectionSeedCount = byId("duration-projection-seed-count");
  const durationProjectionCustomOutput = byId("duration-projection-custom-output");
  const durationProjectionContext = byId("duration-projection-context");
  const durationProjectionWarning = byId("duration-projection-warning");
  function renderCustomDuration() {
    const estimate = analysisLogic.projectedDuration(
      activeDurationProjection,
      durationProjectionSeedCount.value,
    );
    durationProjectionCustomOutput.textContent = estimate == null
      ? "Introdueix un enter positiu"
      : analysisLogic.durationLabel(estimate);
  }

  function renderDurationProjection(projection) {
    activeDurationProjection = projection || null;
    const basis = projection && projection.basis ? projection.basis : {};
    panel.hidden = false;
    durationProjectionStatus.classList.toggle("unsaved", !projection || !projection.available || basis.prepare_only !== false);
    if (!projection || !projection.available) {
      const reasons = {
        run_not_completed: "El resultat no declara una execució completada.",
        duration_unavailable: "El resultat no conté una durada positiva utilitzable.",
        seed_count_unavailable: "El resultat no conté un nombre positiu de llavors seleccionades.",
      };
      durationProjectionStatus.textContent = "No disponible";
      durationProjectionMethod.textContent = reasons[projection && projection.unavailable_reason]
        || "No hi ha prou metadades per calcular una projecció.";
      durationProjectionPresets.replaceChildren();
      durationProjectionSeedCount.disabled = true;
      durationProjectionCustomOutput.textContent = "Sense projecció";
      durationProjectionContext.textContent = "La interfície no completa ni infereix les metadades absents.";
      durationProjectionWarning.textContent = "";
      durationProjectionWarning.hidden = true;
      return;
    }

    durationProjectionStatus.textContent = basis.prepare_only === true
      ? "Només preparació"
      : basis.prepare_only === false ? "Pipeline complet" : "Abast no declarat";
    durationProjectionMethod.textContent = `Fórmula: T(n) = n × D / N, amb D = ${analysisLogic.durationLabel(basis.duration_s)} de temps real de paret i N = ${number(basis.selected_seed_count)} llavors. D ja inclou models, preparació, E/S, pauses i cache observades; no se sumen de nou.`;
    durationProjectionPresets.replaceChildren(...(projection.presets || []).map((preset) => {
      const card = document.createElement("article");
      card.className = "duration-projection-card";
      const label = document.createElement("span");
      label.textContent = `${number(preset.seed_count)} llavors`;
      const estimate = document.createElement("strong");
      estimate.textContent = analysisLogic.durationLabel(preset.estimated_duration_s);
      const note = document.createElement("small");
      note.textContent = "mateixa taxa observada";
      card.append(label, estimate, note);
      return card;
    }));
    durationProjectionSeedCount.disabled = false;
    renderCustomDuration();

    const context = [];
    if (basis.analysis_unit_count != null) {
      context.push(`${number(basis.selected_seed_count)} llavors es van processar com ${number(basis.analysis_unit_count)} unitats d’anàlisi`);
    }
    if (basis.parcel_source) {
      context.push(`parcel·les: ${String(basis.parcel_source).toUpperCase()}`);
    }
    if (basis.parcel_request_interval_s != null) {
      context.push(`pausa configurada: ${number(basis.parcel_request_interval_s, 2)} s per petició`);
    }
    const cache = basis.parcel_cache || {};
    if (Object.keys(cache).length) {
      context.push(`${number(cache.network_requests || 0)} peticions noves · ${number(cache.exact_cache_hits || 0)} hits exactes · ${number(cache.spatial_reuse_hits || 0)} reutilitzacions espacials · ${number(cache.validated_responses || 0)} respostes validades`);
    }
    durationProjectionContext.textContent = context.length
      ? `Condicions observades: ${context.join("; ")}.`
      : "El run no declara condicions parcel·làries addicionals.";
    const scopeWarning = basis.prepare_only === true
      ? " Aquesta taxa cobreix només la preparació, no una segmentació completa."
      : basis.prepare_only == null
        ? " El run no declara si inclou el pipeline complet o només la preparació."
        : "";
    durationProjectionWarning.hidden = false;
    durationProjectionWarning.textContent = `Estimació orientativa: assumeix la mateixa configuració, maquinari, imatgeria, xarxa, proporció d’agrupació i estat de cache.${scopeWarning}`;
  }

  durationProjectionSeedCount.addEventListener("input", renderCustomDuration);
  return {render:renderDurationProjection, clear() {activeDurationProjection = null; panel.hidden = true;}};
}
