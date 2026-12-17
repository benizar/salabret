/** Numeric labels, metadata tables and SVG elements shared by statistics panels. */
import {iconElement, setIconLabel} from '../panels/dom.js';

export const number = (value, digits = 0) => (
  value == null ? "Sense dades" : Number(value).toLocaleString("ca-ES", {
    maximumFractionDigits: digits,
  })
);

export function metric(label, value, note, tone = "") {
  const card = document.createElement("article");
  card.className = `metric ${tone}`.trim();
  const name = document.createElement("span");
  name.className = "field-heading-with-icon";
  name.append(iconElement("analysis"), document.createTextNode(label));
  const amount = document.createElement("strong");
  amount.textContent = value;
  const context = document.createElement("small");
  context.textContent = note;
  card.append(name, amount, context);
  return card;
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

function displayValue(value, key = "") {
  if (value == null || value === "") return "—";
  if (Array.isArray(value)) return value.map((item) => displayValue(item, key)).join(" · ");
  if (typeof value === "object") return Object.entries(value).map(([childKey, item]) => (
    `${childKey.replaceAll("_", " ")}: ${displayValue(item, childKey)}`
  )).join(" · ");
  if (typeof value === "number" && key.endsWith("_bytes")) return byteSize(value);
  if (typeof value === "number") return number(value, 2);
  return String(value);
}

export function dataList(element, values, empty = "Sense dades") {
  const entries = Object.entries(values || {});
  if (!entries.length) {
    const placeholder = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = empty;
    placeholder.append(term);
    element.replaceChildren(placeholder);
    return;
  }
  element.replaceChildren(...entries.map(([key, value]) => {
    const row = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = key.replaceAll("_", " ");
    const detail = document.createElement("dd");
    detail.className = "compact-data-value";
    const fullValue = displayValue(value, key);
    const fingerprint = typeof value === "string" && value.length >= 32 && (
      key.includes("sha256") || key.includes("revision") || /^[a-f\d]+$/i.test(value)
    );
    const text = document.createElement("span");
    text.className = "compact-data-text";
    text.textContent = fingerprint
      ? `${fullValue.slice(0, 12)}…${fullValue.slice(-8)}`
      : fullValue;
    text.title = fullValue;
    detail.append(text);
    if (fingerprint) {
      const copy = document.createElement("button");
      copy.className = "copy-data-value";
      copy.type = "button";
      copy.title = "Copia el valor complet";
      copy.setAttribute("aria-label", `Copia ${key.replaceAll("_", " ")}`);
      setIconLabel(copy, "duplicate", "Copia");
      copy.addEventListener("click", async () => {
        await navigator.clipboard.writeText(fullValue);
        setIconLabel(copy, "duplicate", "Copiat");
        window.setTimeout(() => { setIconLabel(copy, "duplicate", "Copia"); }, 1200);
      });
      detail.append(copy);
    }
    row.append(term, detail);
    return row;
  }));
}

export function tableHeader(labels) {
  const row = document.createElement("tr");
  labels.forEach((label) => {
    const cell = document.createElement("th");
    cell.textContent = label;
    row.append(cell);
  });
  const head = document.createElement("thead");
  head.append(row);
  return head;
}

export const svgElement = (name, attributes = {}) => {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, value));
  return element;
};
