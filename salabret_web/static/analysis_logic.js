(function exposeAnalysisLogic(root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.SalabretAnalysisLogic = api;
}(typeof globalThis === "object" ? globalThis : this, () => {
  "use strict";

  function projectedDuration(projection, seedCount) {
    const count = Number(seedCount);
    const secondsPerSeed = Number(projection && projection.seconds_per_seed);
    if (
      !projection
      || !projection.available
      || !Number.isSafeInteger(count)
      || count < 1
      || !Number.isFinite(secondsPerSeed)
      || secondsPerSeed <= 0
    ) return null;
    const duration = count * secondsPerSeed;
    return Number.isFinite(duration) ? Math.round(duration) : null;
  }

  function durationLabel(value) {
    if (value == null || value === "") return "Sense dades";
    const seconds = Number(value);
    if (!Number.isFinite(seconds) || seconds < 0) return "Sense dades";
    const total = Math.round(seconds);
    if (total < 60) return `${total} s`;
    const minutes = Math.floor(total / 60);
    if (minutes < 60) {
      const remainder = total % 60;
      return remainder ? `${minutes} min ${remainder} s` : `${minutes} min`;
    }
    const hours = Math.floor(minutes / 60);
    if (hours < 24) {
      const remainder = minutes % 60;
      return remainder ? `${hours} h ${remainder} min` : `${hours} h`;
    }
    const days = Math.floor(hours / 24);
    const remainingHours = hours % 24;
    const remainingMinutes = minutes % 60;
    return [
      `${days} ${days === 1 ? "dia" : "dies"}`,
      remainingHours ? `${remainingHours} h` : "",
      remainingMinutes ? `${remainingMinutes} min` : "",
    ].filter(Boolean).join(" ");
  }

  return { durationLabel, projectedDuration };
}));
