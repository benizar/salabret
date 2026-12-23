/** Suggest one provisional shape per pending capture while the pilot is on. */
export function geometryPilot({panel, toggle, pixels}, {preview, update}) {
  let enabled = false;
  let attemptedId;
  let state;

  toggle.addEventListener("click", () => {
    enabled = !enabled;
    attemptedId = undefined;
    update();
  });
  pixels.addEventListener("change", update);

  return {
    sync(next) {
      state = next;
      if (!state.editing) {
        enabled = false;
        attemptedId = undefined;
      }
      panel.hidden = !state.editing;
      panel.disabled = state.busy;
      toggle.disabled = !enabled && state.dirty;
      toggle.setAttribute("aria-pressed", String(enabled));
      pixels.disabled = !state.pixelSize;
      const action = enabled ? "Desactiva" : "Activa";
      const proposal = state.pixelSize
        ? "Previsualitza la Forma màgica i el marge en les captures pendents sense editar."
        : "Previsualitza la Forma màgica sense marge: l’eixida no té una mida de píxel registrada.";
      toggle.title = `${action} el pilot automàtic · ${proposal}`;

      if (!enabled || state.busy || state.dirty || !state.pending || state.id === attemptedId) return;
      const {id} = state;
      queueMicrotask(() => {
        if (!enabled || state.id !== id || !state.pending || state.busy || state.dirty || id === attemptedId) return;
        if (!pixels.disabled && !pixels.reportValidity()) return;
        attemptedId = id;
        preview(pixels.disabled ? 0 : pixels.valueAsNumber);
      });
    },
  };
}
