/** Translate every ring by the same map-space offset, including holes and multipart outlines. */
function centeredGeometry(L, map, geometry, target) {
  const bounds = L.bounds([]);
  function mapPositions(coords, transform) {
    return typeof coords[0] === "number"
      ? transform(coords) : coords.map(child => mapPositions(child, transform));
  }
  const projected = mapPositions(geometry.coordinates, ([lng, lat, ...extra]) => {
    const point = map.project([lat, lng]);
    bounds.extend(point);
    return [point.x, point.y, ...extra];
  });
  const delta = map.project(target).subtract(bounds.getCenter());
  const coordinates = mapPositions(projected, ([x, y, ...extra]) => {
    const {lng, lat} = map.unproject(L.point(x, y).add(delta));
    return [lng, lat, ...extra];
  });
  return {...geometry, coordinates};
}

/** Place copies with the pointer or a map click, scoped to one reviewer and collection. */
export function captureDuplicates(L, map, button, {scope, source, create, feedback}) {
  const container = map.getContainer();
  let clipboard, pointer, placing = false;
  const ready = () => !button.hidden && !button.disabled;

  function copy() {
    if (!ready()) return false;
    clipboard = {scope: scope(), ...source()};
    return true;
  }
  function setPlacing(value) {
    placing = value;
    button.setAttribute("aria-pressed", String(value));
    container.classList.toggle("placing-copy", value);
    feedback(value ? "Fes clic al mapa per situar el centre de la còpia. Esc per cancel·lar." : "");
  }
  function cancel() {
    if (!placing) return false;
    setPlacing(false);
    return true;
  }
  function paste(event) {
    if (!ready() || clipboard?.scope !== scope()) return false;
    const target = event ? map.mouseEventToLatLng(event) : map.getCenter();
    cancel();
    create(clipboard.reference, centeredGeometry(L, map, clipboard.geometry, target));
    return true;
  }

  button.addEventListener("click", () => {
    if (!cancel() && copy()) setPlacing(true);
  });
  container.addEventListener("mousemove", event => { pointer = event; });
  container.addEventListener("mouseleave", () => { pointer = null; });
  container.addEventListener("click", event => {
    if (!placing || event.target.closest(".leaflet-control")) return;
    event.preventDefault();
    event.stopPropagation();
    paste(event);
  }, true);
  return {
    cancel,
    shortcut(event) {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
      const key = event.key.toLowerCase();
      if (key === "c" && window.getSelection()?.isCollapsed && copy()) {
        event.preventDefault();
        feedback("Contorn copiat. Situa el cursor al mapa i prem Ctrl+V per afegir còpies al grup.");
      } else if (key === "v" && paste(pointer)) {
        event.preventDefault();
      }
    },
  };
}

/** Keep deferred group members and their provisional outlines private to this tab. */
export class DeferredCaptures {
  constructor(scope) {
    this.scope = scope;
  }

  entries() {
    const key = `deferred:${this.scope()}`;
    if (this.key !== key) {
      this.key = key;
      try { this.pending = new Map(JSON.parse(sessionStorage.getItem(key))); }
      catch { this.pending = new Map(); }
    }
    return this.pending;
  }

  save() {
    try { sessionStorage.setItem(this.key, JSON.stringify([...this.pending])); }
    catch { /* The in-memory queue is still available. */ }
  }

  defer(id, version, draft, moveToTail = true) {
    const entries = this.entries();
    entries.delete(id);
    entries.set(id, {version, draft, moveToTail});
    this.save();
  }

  take(id, version) {
    const entries = this.entries();
    const entry = entries.get(id);
    if (!entry || !entry.draft) return;
    const draft = entry.draft;
    delete entry.draft;
    this.save();
    if (entry.version === version) return draft;
  }

  order(features, idFor, isPending) {
    const entries = this.entries();
    if (!entries.size) return features;
    const tail = new Map();
    const first = features.filter(feature => {
      const id = idFor(feature);
      if (!entries.get(id)?.moveToTail || !isPending(feature)) return true;
      tail.set(id, feature);
      return false;
    });
    for (const id of entries.keys()) if (tail.has(id)) first.push(tail.get(id));
    return first;
  }
}
