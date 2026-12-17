/** Plot confidence distributions alongside their observed coverage. */
import {byId, iconElement} from '../panels/dom.js';
import {number, svgElement} from './widgets.js';

const confidencePlots = byId("confidence-plots");
function renderBoxplot(distribution) {
  const card = document.createElement("article");
  card.className = "confidence-card";
  const header = document.createElement("header");
  const title = document.createElement("b");
  title.className = "field-heading-with-icon";
  title.append(iconElement("analysis"), document.createTextNode(distribution.model));
  const coverage = document.createElement("span");
  const total = distribution.coverage.with_score + distribution.coverage.without_score;
  coverage.textContent = `${distribution.coverage.with_score}/${total} màscares · ${distribution.metric.replaceAll("_", " ")} · ${distribution.source.replaceAll("_", " ")}`;
  header.append(title, coverage);
  const summaries = distribution.by_human_decision;
  const available = Object.values(summaries).filter(Boolean);
  const domainMax = Math.max(1, ...available.map((summary) => summary.max));
  const left = 105;
  const right = 610;
  const width = right - left;
  const scale = (value) => left + (Number(value) / domainMax) * width;
  const svg = svgElement("svg", {
    viewBox: "0 0 640 154",
    role: "img",
    "aria-label": `Distribució de ${distribution.metric} de ${distribution.model}`,
  });
  [0, 0.25, 0.5, 0.75, 1].forEach((fraction) => {
    const x = left + fraction * width;
    svg.append(svgElement("line", { x1: x, x2: x, y1: 18, y2: 128, class: "plot-grid" }));
    const label = svgElement("text", { x, y: 146, class: "plot-tick" });
    label.textContent = number(domainMax * fraction, 2);
    svg.append(label);
  });
  const labels = { accepted: "Acceptades", removed: "Descartades", pending: "Pendents" };
  Object.entries(labels).forEach(([key, label], index) => {
    const y = 35 + index * 42;
    const text = svgElement("text", { x: 0, y: y + 4, class: "plot-label" });
    text.textContent = label;
    svg.append(text);
    const summary = summaries[key];
    if (!summary) {
      const empty = svgElement("text", { x: left, y: y + 4, class: "plot-empty" });
      empty.textContent = "sense dades";
      svg.append(empty);
      return;
    }
    svg.append(svgElement("line", {
      x1: scale(summary.min), x2: scale(summary.max), y1: y, y2: y,
      class: `plot-whisker ${key}`,
    }));
    svg.append(svgElement("line", {
      x1: scale(summary.min), x2: scale(summary.min), y1: y - 6, y2: y + 6,
      class: `plot-whisker ${key}`,
    }));
    svg.append(svgElement("line", {
      x1: scale(summary.max), x2: scale(summary.max), y1: y - 6, y2: y + 6,
      class: `plot-whisker ${key}`,
    }));
    svg.append(svgElement("rect", {
      x: scale(summary.p25), y: y - 10,
      width: Math.max(2, scale(summary.p75) - scale(summary.p25)), height: 20,
      class: `plot-box ${key}`,
    }));
    svg.append(svgElement("line", {
      x1: scale(summary.median), x2: scale(summary.median), y1: y - 10, y2: y + 10,
      class: "plot-median",
    }));
    svg.append(svgElement("circle", {
      cx: scale(summary.mean), cy: y, r: 3, class: "plot-mean",
    }));
    const count = svgElement("text", {
      x: 635, y: y + 4, class: "plot-count", "text-anchor": "end",
    });
    count.textContent = `n=${summary.count}`;
    svg.append(count);
  });
  const aggregation = document.createElement("p");
  aggregation.className = "chart-note confidence-method";
  aggregation.textContent = distribution.aggregation;
  card.append(header, svg, aggregation);
  return card;
}

export function renderConfidence(data) {
  const series = data.series || [];
  if (!series.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "Aquest paquet no conserva scores enllaçables amb les màscares revisables.";
    confidencePlots.replaceChildren(empty);
    return;
  }
  confidencePlots.replaceChildren(...series.map(renderBoxplot));
}


export function clearConfidence() { confidencePlots.replaceChildren(); }
