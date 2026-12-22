const svgNamespace = "http://www.w3.org/2000/svg";

function shapeButton({id, label, vertices}, preview) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "icon-control";
  button.dataset.shape = id;
  button.title = `${label} · Previsualitza la plantilla d’àrea equivalent`;
  button.setAttribute("aria-label", label);
  const svg = document.createElementNS(svgNamespace, "svg");
  svg.setAttribute("class", "feather-action");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("viewBox", "0 0 24 24");
  const xs = vertices.map(point => point[0]);
  const ys = vertices.map(point => point[1]);
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minY = Math.min(...ys), maxY = Math.max(...ys);
  const scale = 17 / Math.max(maxX - minX, maxY - minY);
  const polygon = document.createElementNS(svgNamespace, "polygon");
  polygon.setAttribute("points", vertices.map(([x, y]) => (
    `${12 + (x - (minX + maxX) / 2) * scale},${12 - (y - (minY + maxY) / 2) * scale}`
  )).join(" "));
  svg.append(polygon);
  button.append(svg);
  button.addEventListener("click", () => preview(id));
  return button;
}

/** Render the YAML-backed catalogue and bind previews without storing geometry. */
export function geometryPresets(panel, preview) {
  const automatic = panel.querySelector("#magic-shape");
  const choices = panel.querySelector("#shape-choices");
  const message = panel.querySelector("#shape-catalog-status");
  automatic.addEventListener("click", () => preview("auto_shape"));
  panel.querySelectorAll("[data-hull]").forEach(button => {
    button.addEventListener("click", () => preview(button.dataset.hull, {preset: false}));
  });
  return async function load(request) {
    try {
      const entries = await request();
      choices.replaceChildren(...entries.map(entry => shapeButton(entry, preview)));
      automatic.disabled = !entries.length;
      message.textContent = "";
    } catch (error) {
      choices.replaceChildren();
      automatic.disabled = true;
      message.textContent = error.message;
    }
  };
}
