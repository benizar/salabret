/** Compare compatible cohorts while respecting incomplete reviews. */
import {byId} from '../panels/dom.js';
import {number, tableHeader} from './widgets.js';

const comparisonPanel = byId("comparison-panel");
const comparisonStatus = byId("comparison-status");
const comparisonExplanation = byId("comparison-explanation");
const comparisonTable = byId("comparison-table");
export function comparisonCompatibility(current, baseline) {
  const issues = [];
  const currentExperiment = current.experiment || {};
  const baselineExperiment = baseline.experiment || {};
  if (!currentExperiment.source_sha256 || !baselineExperiment.source_sha256) {
    issues.push("falta el hash de la font");
  } else if (currentExperiment.source_sha256 !== baselineExperiment.source_sha256) {
    issues.push("la font de llavors és diferent");
  }
  if (
    !currentExperiment.source_selection_sha256
    || !baselineExperiment.source_selection_sha256
  ) {
    issues.push("falta l’empremta de la selecció de llavors");
  } else if (
    currentExperiment.source_selection_sha256
    !== baselineExperiment.source_selection_sha256
  ) {
    issues.push("la selecció de llavors no coincideix");
  }
  if (
    !currentExperiment.imagery_configuration_sha256
    || !baselineExperiment.imagery_configuration_sha256
  ) {
    issues.push("falta l’empremta de la imatgeria");
  } else if (
    currentExperiment.imagery_configuration_sha256
    !== baselineExperiment.imagery_configuration_sha256
  ) {
    issues.push("la imatgeria no coincideix");
  }
  const currentDuplicates = current.duplicate_policy;
  const baselineDuplicates = baseline.duplicate_policy;
  if (!currentDuplicates || !baselineDuplicates) {
    issues.push("falta la política de deduplicació");
  } else if (currentDuplicates.scope !== baselineDuplicates.scope) {
    issues.push("l’abast de la deduplicació és diferent");
  } else if (Object.keys(currentDuplicates).some((key) => currentDuplicates[key] !== baselineDuplicates[key])) {
    issues.push("els llindars de deduplicació són diferents");
  }
  return { compatible: issues.length === 0, issues };
}

export function renderComparison(current, baseline) {
  if (!baseline) {
    comparisonPanel.hidden = true;
    comparisonTable.replaceChildren();
    return;
  }
  const compatibility = comparisonCompatibility(current, baseline);
  const complete = current.summary.reviewed_percent === 100
    && baseline.summary.reviewed_percent === 100;
  comparisonPanel.hidden = false;
  comparisonStatus.textContent = compatibility.compatible ? "Cohort compatible" : "No comparable";
  comparisonStatus.classList.toggle("unsaved", !compatibility.compatible);
  comparisonExplanation.textContent = compatibility.compatible
    ? complete
      ? "Coincideixen la font, la selecció, la imatgeria i la deduplicació. Les diferències descriuen els resultats revisats, sense mesurar l’encert dels models."
      : "Coincideixen la font, la selecció, la imatgeria i la deduplicació, però la revisió és incompleta en almenys un resultat; no es calculen diferències de decisions."
    : `Comparació informativa sense deltes: ${compatibility.issues.join("; ")}.`;
  const rows = [
    ["Màscares", "total", false],
    ["Revisió", "reviewed_percent", true],
    ["Acceptades", "accepted", true],
    ["Descartades", "removed", true],
    ["Pendents", "pending", true],
    ["Àrea acceptada (m²)", "accepted_area_m2", true],
  ];
  const body = document.createElement("tbody");
  rows.forEach(([label, key, reviewOutcome]) => {
    const row = document.createElement("tr");
    const baselineValue = baseline.summary[key];
    const currentValue = current.summary[key];
    const deltaAllowed = compatibility.compatible && (!reviewOutcome || complete);
    [
      label,
      number(baselineValue, key.includes("percent") || key.includes("area") ? 1 : 0),
      number(currentValue, key.includes("percent") || key.includes("area") ? 1 : 0),
      deltaAllowed && baselineValue != null && currentValue != null
        ? number(Number(currentValue) - Number(baselineValue), 1)
        : "—",
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    body.append(row);
  });
  comparisonTable.replaceChildren(
    tableHeader(["Mètrica", "Referència", "Seleccionat", "Delta"]),
    body,
  );
}
