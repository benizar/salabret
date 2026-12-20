/** Compact comparisons of review outcomes and distributions. */
import {reviewModelLabel} from '/static/model-evidence.mjs';
import {byId} from '../panels/dom.js';
import {number} from './widgets.js';

const bars = byId("model-review-bars");
const plots = byId("confidence-plots");
const metric = byId("review-plot-metric");
const method = byId("review-plot-method");
const scopeNote = byId("model-review-scope");
const scopeNotes = {
  global: "Deduplicació global: si coincidixen diversos models, només compta el del contorn retingut. Les barres descriuen la cua de revisió.",
  proposal_model: "Deduplicació dins de cada model: es conserven els contorns coincidents de models diferents. Les barres descriuen les decisions de revisió.",
};
const outcomes = [
  ["accepted", "Acceptades sense edició"],
  ["accepted_edited", "Acceptades amb edició"],
  ["alternative", "Alternatives o duplicades"],
  ["removed", "Altres descarts"],
  ["omitted", "Omeses"],
  ["pending", "Pendents"],
];
const scoreDecisions = [
  ["accepted", "Acceptades"], ["removed", "Descartades"], ["pending", "Pendents"],
];
const modelLabel = ({model, origin}) => origin === "manual" ? "Creació manual"
  : reviewModelLabel(model) || "Sense model atribuïble";

function node(tag, className = "", text = "") {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

function legend(categories) {
  const list = node("ul", "compact-chart-legend");
  for (const [key, label] of categories) {
    const item = node("li", `chart-${key}`, label);
    list.append(item);
  }
  return list;
}

function track(label) {
  const element = node("div", "compact-chart-track");
  element.setAttribute("role", "img");
  element.setAttribute("aria-label", label);
  element.title = label;
  return element;
}

function chartRow(label, figure, count) {
  const row = node("div", "compact-chart-row");
  row.append(node("strong", "compact-chart-name", label), figure, node("span", "compact-chart-count", count));
  return row;
}

function renderBars(series) {
  if (!series.length) {
    bars.replaceChildren(node("p", "chart-note", "No hi ha màscares revisables en aquesta calada."));
    return;
  }
  const totals = series.map(({outcomes: counts}) => Object.values(counts).reduce((a, b) => a + b, 0));
  const max = Math.max(...totals);
  const rows = series.map((entry, index) => {
    const label = modelLabel(entry);
    const values = outcomes.map(([key, name]) => [key, name, entry.outcomes[key] || 0]);
    const figure = track(`${label}: ${values.filter(([, , count]) => count)
      .map(([, name, count]) => `${name}: ${number(count)}`).join(", ")}`);
    figure.classList.add("compact-stack");
    for (const [key, name, count] of values.filter(([, , count]) => count)) {
      const segment = node("span", `chart-${key}`);
      segment.style.width = `${100 * count / max}%`;
      segment.title = `${name}: ${number(count)}`;
      segment.append(node("span", "compact-stack-count", number(count)));
      figure.append(segment);
    }
    return chartRow(label, figure, number(totals[index]));
  });
  bars.replaceChildren(legend(outcomes), ...rows);
}

function boxTrack(summary, label, scale, tone) {
  const title = `${label} · n=${number(summary.count)} · mínim ${number(summary.min, 3)} · `
    + `P25 ${number(summary.p25, 3)} · mediana ${number(summary.median, 3)} · `
    + `mitjana ${number(summary.mean, 3)} · P75 ${number(summary.p75, 3)} · màxim ${number(summary.max, 3)}`;
  const figure = track(title);
  figure.classList.add(`chart-${tone}`);
  const mark = (kind, from, to = from) => {
    const element = node("span", `compact-plot-${kind}`);
    element.style.left = `${scale(from)}%`;
    element.style.width = `${scale(to) - scale(from)}%`;
    return element;
  };
  if (summary.count === 1) {
    figure.append(mark("point", summary.mean));
    return figure;
  }
  figure.append(mark("whisker", summary.min, summary.max), mark("cap", summary.min),
    mark("cap", summary.max), mark("box", summary.p25, summary.p75),
    mark("median", summary.median), mark("mean", summary.mean));
  return figure;
}

function axis(minimum, maximum) {
  const labels = node("div", "compact-chart-ticks");
  for (let quarter = 0; quarter <= 4; quarter++) {
    labels.append(node("span", "", number(minimum + (maximum - minimum) * quarter / 4, 2)));
  }
  return chartRow("", labels, "");
}

function renderBoxes({model_review: {series}, confidence_distributions: {series: scores}, model_consensus: consensus}) {
  const selection = metric.value;
  if (selection === "scores") {
    method.textContent = "Puntuacions per decisió; els models poden usar escales diferents i no calibrades.";
    const groups = scores.filter((entry) => entry.overall);
    if (!groups.length) {
      plots.replaceChildren(node("p", "chart-note", "El paquet no conserva puntuacions enllaçables."));
      return;
    }
    const min = Math.min(0, ...groups.map(({overall}) => overall.min));
    const max = Math.max(1, ...groups.map(({overall}) => overall.max));
    const scale = (value) => 100 * (value - min) / (max - min);
    const rows = groups.map((entry) => {
      const name = reviewModelLabel(entry.model);
      const scoreName = entry.metric === "validation_positive_score" ? "Validació positiva" : "Puntuació";
      const source = entry.source === "linked_detections" ? "deteccions enllaçades" : "màscara";
      const group = node("div", "compact-chart-group");
      const title = node("strong", "compact-chart-name", name);
      title.append(node("small", "", `${scoreName} · ${source}`));
      const strips = node("div", "compact-chart-strips");
      for (const [key, label] of scoreDecisions) {
        const summary = entry.by_human_decision[key];
        if (summary) {
          strips.append(boxTrack(summary, `${name} · ${label}`, scale, key),
            node("span", "compact-chart-count", `n=${number(summary.count)}`));
        }
      }
      group.append(title, strips);
      return group;
    });
    plots.replaceChildren(legend(scoreDecisions), ...rows, axis(min, max));
    return;
  }

  if (selection === "box_iou") {
    method.textContent = "IoU mitjà de les caixes dins de cada grup de consens amb més d’un model. Només descriu els grups trobats.";
    const groups = (consensus?.combinations || []).filter(({models, mean_iou: iou}) => models.length > 1 && iou);
    if (!groups.length) {
      plots.replaceChildren(node("p", "chart-note", "No hi ha grups de consens comparables entre models."));
      return;
    }
    plots.replaceChildren(...groups.map(({models, mean_iou: iou}) => {
      const name = models.map(reviewModelLabel).join(" + ");
      return chartRow(name, boxTrack(iou, `IoU de caixes · ${name}`, (value) => 100 * value, "accepted_edited"),
        `n=${number(iou.count)}`);
    }), axis(0, 1));
    return;
  }

  method.textContent = "Contorn original comparat amb el contorn final acceptat de la mateixa màscara. Mesura la magnitud de l’edició.";
  const candidates = series.filter(({outcomes: values}) => values.accepted_edited);
  const label = selection === "edit_iou" ? "IoU" : "Dice";
  if (!candidates.length) {
    plots.replaceChildren(node("p", "chart-note", "Encara no hi ha màscares editades i acceptades."));
    return;
  }
  plots.replaceChildren(...candidates.map((entry) => {
    const name = modelLabel(entry);
    const summary = entry[selection];
    const eligible = entry.outcomes.accepted_edited;
    return chartRow(name, summary ? boxTrack(summary, `${label} · ${name}`, (value) => 100 * value, "accepted_edited")
      : node("span", "chart-note", "Sense geometria original comparable"),
    `n=${summary?.count || 0}/${eligible}`);
  }), axis(0, 1));
}

let data = null;
metric.addEventListener("change", () => {
  if (data) renderBoxes(data);
});

export function renderReviewCharts(statistics) {
  data = statistics;
  scopeNote.textContent = scopeNotes[data.duplicate_policy?.scope]
    || "El paquet no registra l’abast de la deduplicació. Les barres descriuen la cua que s’ha pogut revisar.";
  renderBars(data.model_review.series);
  renderBoxes(data);
}

export function clearReviewCharts() {
  data = null;
  bars.replaceChildren();
  plots.replaceChildren();
  method.textContent = "";
  scopeNote.textContent = "";
}
