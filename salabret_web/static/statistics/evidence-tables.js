/** Confidence, provenance and measured performance tables. */
import {byId} from '../panels/dom.js';
import {number, tableHeader, svgElement} from './widgets.js';

const gradeTable = byId("grade-table");
const provenanceTable = byId("provenance-table");
const modelTable = byId("model-table");
export function renderGrades(data) {
  const labels = {
    green: "Confiança alta",
    orange: "Confiança mitjana",
    red: "Confiança baixa",
    none: "Sense confiança",
  };
  const body = document.createElement("tbody");
  Object.entries(labels).forEach(([grade, text]) => {
    const row = document.createElement("tr");
    const label = document.createElement("td");
    const dot = document.createElement("i");
    dot.className = `grade-dot ${grade}`;
    label.append(dot, text);
    row.append(label);
    const matrix = data.decision_matrix[grade];
    [data.counts[grade], matrix.accepted, matrix.removed, matrix.pending].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = number(value);
      row.append(cell);
    });
    body.append(row);
  });
  gradeTable.replaceChildren(
    tableHeader(["Confiança", "Total", "Acceptades", "Descartades", "Pendents"]),
    body,
  );
}

export function renderProvenance(data) {
  const labels = {
    original: "Original del pipeline",
    edited: "Geometria editada",
    manual: "Creada manualment",
  };
  const body = document.createElement("tbody");
  Object.entries(labels).forEach(([origin, text]) => {
    const row = document.createElement("tr");
    const label = document.createElement("td");
    let icon;
    if (origin === "original") {
      icon = document.createElement("i");
      icon.className = "provenance-original";
    } else {
      icon = svgElement("svg", {
        class: `review-badge review-status-accepted review-origin-${origin}`,
        viewBox: "0 0 24 24",
        "aria-hidden": "true",
      });
      icon.append(svgElement("circle", { cx: 12, cy: 12, r: 10 }));
      icon.append(svgElement("path", {
        d: origin === "edited"
          ? "M8.4 14.2 14.6 8l2.4 2.4-6.2 6.2-3.2.8.8-3.2Z"
          : "M12 7v10M7 12h10",
      }));
    }
    label.append(icon, text);
    row.append(label);
    const matrix = data.decision_matrix[origin];
    [
      data.counts[origin],
      matrix.accepted,
      matrix.removed,
      matrix.pending,
      data.area_m2[origin] == null ? "—" : `${number(data.area_m2[origin], 1)} m²`,
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    body.append(row);
  });
  provenanceTable.replaceChildren(
    tableHeader(["Procedència", "Total", "Acceptades", "Descartades", "Pendents", "Àrea"]),
    body,
  );
}

export function renderModels(performance) {
  const body = document.createElement("tbody");
  Object.entries(performance.models || {}).forEach(([name, data]) => {
    const row = document.createElement("tr");
    const countEntries = Object.entries(data)
      .filter(([key]) => key.endsWith("_count"))
      .map(([key, value]) => `${key.replaceAll("_", " ")}: ${value}`)
      .join(" · ");
    [
      name,
      data.status || "—",
      data.device || "—",
      data.time_s == null ? "—" : `${number(data.time_s, 1)} s`,
      countEntries || "—",
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    body.append(row);
  });
  modelTable.replaceChildren(
    tableHeader(["Model", "Estat", "Dispositiu", "Temps", "Resultats"]),
    body,
  );
}


export function clearEvidenceTables() {
  for (const table of [gradeTable, provenanceTable, modelTable]) table.replaceChildren();
}
