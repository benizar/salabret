/** Suggest one provisional shape per pending capture while the pilot is on. */
export function geometryPilot({margin, toggle, pixels}, {preview, update}) {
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
    remember(operation, label) {
      shape = {operation, label};
      attemptedId = state.id;
    },
    sync(next) {
      state = next;
      if (!state.editing) {
        enabled = false;
        shape = defaultShape;
        attemptedId = undefined;
      }
      toggle.hidden = margin.hidden = !state.editing;
      toggle.disabled = state.busy;
      toggle.setAttribute("aria-pressed", String(enabled));
      pixels.disabled = state.busy || !state.pixelSize;
      const action = enabled ? "Desactiva" : "Activa";
      const proposal = state.pixelSize
        ? "Aplica la forma i el marge a les captures pendents sense editar."
        : "Aplica la forma sense marge: l’eixida no té una mida de píxel registrada.";
      toggle.title = `${action} el pilot automàtic · ${shape.label}. ${proposal}`;

      if (!enabled || state.busy || state.dirty || !state.pending || state.id === attemptedId) return;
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
