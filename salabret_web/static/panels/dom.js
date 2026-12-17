/** Shared controls of the project, calada and analysis workbenches. */
export const byId = id => document.getElementById(id);

export function iconElement(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg'), use = document.createElementNS(ns, 'use');
  svg.classList.add('ui-icon'); svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', `/static/workbench.svg#${name}`); svg.append(use);
  return svg;
}

export function setIconLabel(element, name, label) {
  element.classList.add('button-with-icon');
  const text = document.createElement('span'); text.textContent = label;
  element.replaceChildren(iconElement(name), text); return element;
}

export function replaceOptions(element, values, selected = '') {
  element.replaceChildren(...values.map(({value, label}) => new Option(label, value, false, value === selected)));
}
