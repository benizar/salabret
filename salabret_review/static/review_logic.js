(function exposeReviewLogic(root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.SalabretReviewLogic = api;
}(typeof globalThis === "object" ? globalThis : this, () => {
  "use strict";

  function maskModelLineage(properties, contributions = []) {
    if (properties._review_manually_created === true) return [];
    const normalize = (value) => String(value || "").trim().toLowerCase().replace(/_crop$/, "");
    const representative = normalize(properties.representative_prompt_model);
    if (representative) return [representative];
    const representatives = contributions.filter((row) => (
      (row.roles || []).includes("representative_geometry")
    ));
    const generators = representatives.length ? representatives : contributions.filter((row) => (
      (row.mask_ids || []).length || (row.roles || []).includes("proposal")
    ));
    const declared = properties.proposal_models || properties.prompt_models || [];
    const models = generators.length
      ? generators.map((row) => row.model)
      : Array.isArray(declared) ? declared : [declared];
    return [...new Set(models.map(normalize).filter(Boolean))];
  }

  function metadataValue(value) {
    if (value === null || value === undefined) return "";
    return typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
  }

  return { maskModelLineage, metadataValue };
}));
