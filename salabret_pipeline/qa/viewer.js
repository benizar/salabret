
const cases = JSON.parse(document.getElementById("case-data").textContent);
const viewer = document.getElementById("case-viewer");
const viewerImage = document.getElementById("viewer-image");
const viewerCanvas = document.getElementById("viewer-canvas");
const viewerStage = document.getElementById("viewer-stage");
const viewerTitle = document.getElementById("viewer-title");
const viewerPosition = document.getElementById("viewer-position");
const svgLink = document.getElementById("viewer-svg-link");
const metadataLink = document.getElementById("viewer-metadata-link");
const zoomValue = document.getElementById("zoom-value");
let currentIndex = 0;
let zoom = 1;
let fitMode = false;
let pointerStart = null;

function viewerMetrics() {
  const style = getComputedStyle(viewerCanvas);
  const horizontalPadding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
  const verticalPadding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  return {
    horizontalPadding,
    verticalPadding,
    usableWidth: Math.max(1, viewerStage.clientWidth - horizontalPadding),
    usableHeight: Math.max(1, viewerStage.clientHeight - verticalPadding),
  };
}

function applyZoom(nextZoom, preserveFit = false) {
  if (!preserveFit) fitMode = false;
  zoom = Math.max(0.25, Math.min(3, nextZoom));
  const metrics = viewerMetrics();
  const imageWidth = metrics.usableWidth * zoom;
  viewerImage.style.width = `${imageWidth}px`;
  viewerCanvas.style.width = `${Math.max(viewerStage.clientWidth, imageWidth + metrics.horizontalPadding)}px`;
  zoomValue.textContent = `${Math.round(zoom * 100)}%`;
}

function fitWholeCase() {
  if (!viewerImage.naturalWidth || !viewerImage.naturalHeight) return;
  fitMode = true;
  const metrics = viewerMetrics();
  const heightAtFullWidth = metrics.usableWidth
    * viewerImage.naturalHeight / viewerImage.naturalWidth;
  applyZoom(Math.min(1, metrics.usableHeight / heightAtFullWidth), true);
}

function showCase(index, updateHash = true) {
  if (!cases.length) return;
  currentIndex = (index + cases.length) % cases.length;
  const item = cases[currentIndex];
  viewerImage.src = item.svg;
  viewerImage.alt = `Composició de la mostra ${item.id}`;
  viewerTitle.textContent = `FID ${item.fid} · ${item.id}`;
  viewerPosition.textContent = `${currentIndex + 1} / ${cases.length} · ${item.orthophoto}`;
  svgLink.href = item.svg;
  metadataLink.href = item.metadata;
  if (!viewer.open) viewer.showModal();
  applyZoom(1);
  viewerStage.scrollTo(0, 0);
  if (updateHash) history.replaceState(null, "", `#case=${encodeURIComponent(item.id)}`);
}

function moveCase(step) {
  showCase(currentIndex + step);
}

document.querySelectorAll("[data-open-case]").forEach((button) => {
  button.addEventListener("click", () => showCase(Number(button.dataset.openCase)));
});
document.getElementById("viewer-close").addEventListener("click", () => viewer.close());
document.querySelectorAll("[data-case-step]").forEach((button) => {
  button.addEventListener("click", () => moveCase(Number(button.dataset.caseStep)));
});
document.getElementById("zoom-in").addEventListener("click", () => applyZoom(zoom + 0.25));
document.getElementById("zoom-out").addEventListener("click", () => applyZoom(zoom - 0.25));
document.getElementById("zoom-width").addEventListener("click", () => applyZoom(1));
document.getElementById("zoom-fit").addEventListener("click", fitWholeCase);
viewerImage.addEventListener("load", () => {
  if (fitMode) fitWholeCase();
  else applyZoom(zoom, true);
  viewerStage.scrollTo(0, 0);
});
window.addEventListener("resize", () => {
  if (!viewer.open) return;
  if (fitMode) fitWholeCase();
  else applyZoom(zoom, true);
});

viewer.addEventListener("close", () => {
  history.replaceState(null, "", `${location.pathname}${location.search}`);
  viewerImage.removeAttribute("src");
});
viewer.addEventListener("click", (event) => {
  if (event.target === viewer) viewer.close();
});
viewer.addEventListener("keydown", (event) => {
  if (event.key === "ArrowLeft") moveCase(-1);
  if (event.key === "ArrowRight") moveCase(1);
  if (event.key === "+" || event.key === "=") applyZoom(zoom + 0.25);
  if (event.key === "-") applyZoom(zoom - 0.25);
  if (event.key === "0") applyZoom(1);
  if (event.key.toLowerCase() === "f") fitWholeCase();
});
viewerImage.addEventListener("pointerdown", (event) => {
  pointerStart = event.clientX;
});
viewerImage.addEventListener("pointerup", (event) => {
  if (pointerStart === null || zoom > 1) return;
  const distance = event.clientX - pointerStart;
  pointerStart = null;
  if (Math.abs(distance) > 60) moveCase(distance > 0 ? -1 : 1);
});

const hashMatch = decodeURIComponent(location.hash).match(/^#case=(.+)$/);
if (hashMatch) {
  const index = cases.findIndex((item) => item.id === hashMatch[1]);
  if (index >= 0) showCase(index, false);
}
