/** Suggest one provisional shape per pending capture while the pilot is on. */
export function geometryPilot({toggle, pixels, shapes}, {preview, update}) {
  const defaultShape = {operation: "auto_shape", label: "Forma màgica"};
  let shape = defaultShape;
  let enabled = false;
  let attemptedId;
  let state;

  toggle.addEventListener("click", () => {
    enabled = !enabled;
    attemptedId = state.dirty ? state.id : undefined;
    update();
  });
  pixels.addEventListener("change", update);

  return {
    skip(id) {
      attemptedId = id;
    },
    remember(operation, label) {
      shape = {operation, label};
      attemptedId = state.id;
    },
    sync(next) {
      state = next;
      if (!state.editing && !state.suspended) {
        enabled = false;
        shape = defaultShape;
        attemptedId = undefined;
      }
      toggle.hidden = !state.editing;
      const running = enabled && state.available;
      toggle.disabled = state.busy || !state.available;
      toggle.setAttribute("aria-pressed", String(running));
      for (const button of shapes.querySelectorAll("[data-shape], [data-hull]")) {
        const selected = (button.dataset.shape || button.dataset.hull) === shape.operation;
        if (running) button.setAttribute("aria-pressed", String(selected));
        else button.removeAttribute("aria-pressed");
      }
      pixels.disabled = state.busy || !state.pixelSize;
      pixels.title = state.pixelSize
        ? "Marge d’ortofoto de les autoformes: negatiu per reduir, positiu per ampliar i zero per aplicar només la forma"
        : "La calada no té una mida de píxel registrada. S’aplica la forma sense marge.";
      const action = enabled ? "Desactiva" : "Activa";
      const proposal = state.pixelSize
        ? "Aplica la forma i el marge a les captures pendents sense editar."
        : "Aplica la forma sense marge: l’eixida no té una mida de píxel registrada.";
      toggle.title = state.available
        ? `${action} el pilot automàtic · ${shape.label}. ${proposal}`
        : "Pilot automàtic disponible amb una sola captura";

      if (!running || state.busy || state.dirty || !state.pending || state.id === attemptedId) return;
      const {id} = state;
      queueMicrotask(() => {
        if (!enabled || state.id !== id || !state.pending || state.busy || state.dirty || id === attemptedId) return;
        if (!pixels.disabled && !pixels.reportValidity()) return;
        attemptedId = id;
        preview(shape.operation, pixels.disabled ? 0 : pixels.valueAsNumber);
      });
    },
  };
}
