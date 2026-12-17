/** Display and recover model provenance from current and legacy mask features. */
export const metadata = (feature) => feature?.properties || {};
export const itemId = (feature) => metadata(feature)._review_item_id;
export const propertyList = (value) => (
  Array.isArray(value) ? value.map(String).join(", ") : value ? String(value) : ""
);
const modelLabels = {
  solarseg: "SolarSeg",
  agademer: "Agademer",
  deeppvmapper: "DeepPVMapper",
  owlv2: "OWLv2",
  owlv2_crop: "OWLv2",
  groundingdino: "GroundingDINO",
  groundingdino_crop: "GroundingDINO",
  yolo_world: "YOLO-World",
  yolo_world_crop: "YOLO-World",
  omdet: "OmDet",
  omdet_crop: "OmDet",
};
const normalizedReviewModel = (value) => String(value || "")
  .trim()
  .toLowerCase()
  .replace(/_crop$/, "");
export const reviewModelLabel = (value) => {
  const model = String(value || "").trim();
  return modelLabels[normalizedReviewModel(model)] || modelLabels[model] || model;
};
export const propertyValues = (value) => (
  Array.isArray(value) ? value.map(String) : value ? [String(value)] : []
);
export const modelList = (value) => [...new Map(propertyValues(value).map((model) => [
  normalizedReviewModel(model),
  reviewModelLabel(model),
])).values()].join(", ");
export const segmenterLabel = (value) => {
  if (!value) return "";
  if (value === "sam2") return "SAM2";
  if (value.endsWith("_native")) {
    const model = value.slice(0, -"_native".length);
    return `màscara nativa de ${modelLabels[model] || model}`;
  }
  return modelLabels[value] || value;
};
export const detectionSummary = (properties) => {
  const promptModels = propertyValues(
    properties.proposal_models || properties.prompt_models,
  );
  const representativeModel = properties.representative_prompt_model
    || (promptModels.length === 1 ? promptModels[0] : "");
  const representativeSegmenter = properties.representative_segmenter
    || (propertyValues(properties.segmenters).length === 1
      ? propertyValues(properties.segmenters)[0]
      : "");
  const validatorModels = propertyValues(properties.validator_models);
  const qualityFlags = propertyValues(properties.segmentation_quality_flags);
  const geometryWarning = qualityFlags.some((flag) => (
    flag === "low_prompt_overlap" || flag === "mask_exceeds_prompt"
  ));
  return [
    representativeModel || representativeSegmenter
      ? [
        representativeModel ? modelList([representativeModel]) : "",
        representativeSegmenter === "sam2"
          ? "SAM2"
          : representativeSegmenter ? "màscara nativa" : "",
      ].filter(Boolean).join(" · ")
      : "",
    geometryWarning ? "geometria fora del prompt" : "",
    Number(properties.validator_rejected_count || 0) > 0
      ? `${modelList(validatorModels) || "Un validador"} discrepa`
      : "",
  ].filter(Boolean).join(" · ");
};

function legacyModelContributions(
  properties,
  maskFeatures = [],
  detectionFeatures = [],
) {
  const rows = new Map();
  const rowFor = (model) => {
    if (!rows.has(model)) {
      rows.set(model, {
        model,
        roles: new Set(),
        detection_ids: new Set(),
        labels: new Set(),
        scores: new Set(),
        mask_ids: new Set(),
        consensus_ids: new Set(),
        segmenters: new Set(),
        validator_accepted_count: 0,
        validator_rejected_count: 0,
        validator_positive_labels: new Set(),
        validator_negative_labels: new Set(),
      });
    }
    return rows.get(model);
  };
  const sourceMaskIds = new Set(propertyValues(properties.source_mask_ids));
  const sourceDetectionIds = new Set(
    propertyValues(properties.source_detection_ids),
  );
  const proposalModels = new Set(propertyValues(
    properties.proposal_models || properties.prompt_models,
  ));
  const sourceMasks = maskFeatures.filter((feature) => (
    sourceMaskIds.has(String(feature.properties?.mask_id || ""))
  ));
  sourceMasks.forEach((feature) => {
    const values = feature.properties || {};
    const model = values.proposal_model || values.prompt_model;
    if (!model) return;
    const row = rowFor(String(model));
    row.roles.add("proposal");
    if (values.mask_id) row.mask_ids.add(String(values.mask_id));
    if (values.consensus_id) row.consensus_ids.add(String(values.consensus_id));
    if (values.prompt_label) row.labels.add(String(values.prompt_label));
    if (values.prompt_score !== null && values.prompt_score !== undefined) {
      row.scores.add(Number(values.prompt_score));
    }
    if (values.segmenter) row.segmenters.add(String(values.segmenter));
  });
  detectionFeatures.forEach((feature) => {
    const values = feature.properties || {};
    const detectionId = String(values.detection_id || "");
    const validationSourceId = String(
      values.appearance_validation_source_detection_id || "",
    );
    if (!sourceDetectionIds.has(detectionId)
      && !sourceDetectionIds.has(validationSourceId)) return;
    const model = String(values.model || "");
    if (!model) return;
    const row = rowFor(model);
    row.detection_ids.add(detectionId);
    if (values.label) row.labels.add(String(values.label));
    if (values.score !== null && values.score !== undefined) {
      row.scores.add(Number(values.score));
    }
    const isValidator = values.appearance_validation_accepted !== null
      && values.appearance_validation_accepted !== undefined;
    row.roles.add(isValidator
      ? "validator"
      : proposalModels.has(model) ? "proposal" : "consensus_support");
    if (isValidator) {
      const accepted = values.appearance_validation_accepted === true
        || values.appearance_validation_accepted === 1
        || values.appearance_validation_accepted === "True";
      row[accepted
        ? "validator_accepted_count"
        : "validator_rejected_count"] += 1;
      if (values.appearance_validation_positive_label) {
        row.validator_positive_labels.add(
          String(values.appearance_validation_positive_label),
        );
      }
      if (values.appearance_validation_negative_label) {
        row.validator_negative_labels.add(
          String(values.appearance_validation_negative_label),
        );
      }
    }
  });
  propertyValues(properties.source_models).forEach((model) => {
    const row = rowFor(model);
    if (!proposalModels.has(model)) row.roles.add("consensus_support");
  });
  propertyValues(properties.validator_models).forEach((model) => {
    rowFor(model).roles.add("validator");
  });
  const representativeModel = properties.representative_prompt_model
    || (proposalModels.size === 1 ? [...proposalModels][0] : "");
  if (representativeModel) rowFor(representativeModel).roles.add(
    "representative_geometry",
  );
  const roleOrder = [
    "representative_geometry", "proposal", "consensus_support", "validator",
  ];
  return [...rows.values()].map((row) => ({
    ...row,
    roles: [...row.roles].sort(
      (first, second) => roleOrder.indexOf(first) - roleOrder.indexOf(second),
    ),
    detection_ids: [...row.detection_ids].sort(),
    labels: [...row.labels].sort(),
    scores: [...row.scores].filter(Number.isFinite).sort((a, b) => b - a),
    mask_ids: [...row.mask_ids].sort(),
    consensus_ids: [...row.consensus_ids].sort(),
    segmenters: [...row.segmenters].sort(),
    validator_positive_labels: [...row.validator_positive_labels].sort(),
    validator_negative_labels: [...row.validator_negative_labels].sort(),
  })).sort((first, second) => first.model.localeCompare(second.model));
}

export const reviewModelContributions = (properties) => (
  Array.isArray(properties.model_contributions)
    ? properties.model_contributions
    : legacyModelContributions(properties)
);
export const reviewModelLineage = (properties) => (
  window.SalabretReviewLogic.maskModelLineage(
    properties, reviewModelContributions(properties),
  )
);

export function enrichReviewModelEvidence(item, documents) {
  const properties = metadata(item);
  const hasModelContributions = Array.isArray(
    properties.model_contributions,
  );
  const maskFeatures = documents.find(([layer]) => layer === "masks")
    ?.[1]?.features || [];
  const detectionFeatures = documents.find(([layer]) => layer === "detections")
    ?.[1]?.features || [];
  const representative = maskFeatures.find((feature) => (
    String(feature.properties?.mask_id || "")
      === String(properties.representative_mask_id || "")
  ));
  if (representative) {
    const values = representative.properties || {};
    properties.representative_consensus_id ||= values.consensus_id || null;
    properties.representative_prompt_model ||=
      values.proposal_model || values.prompt_model || null;
    properties.representative_prompt_label ||= values.prompt_label || null;
    properties.representative_prompt_score ??= values.prompt_score ?? null;
    properties.representative_segmenter ||= values.segmenter || null;
    properties.representative_prompt_overlap_fraction ??=
      values.prompt_overlap_fraction ?? null;
    properties.representative_mask_to_prompt_area_ratio ??=
      values.mask_to_prompt_area_ratio ?? null;
    if (!Array.isArray(properties.segmentation_quality_flags)) {
      const flags = [];
      if (
        properties.representative_segmenter === "sam2"
        && Number(properties.representative_prompt_overlap_fraction) < 0.75
      ) flags.push("low_prompt_overlap");
      if (
        properties.representative_segmenter === "sam2"
        && Number(properties.representative_mask_to_prompt_area_ratio) > 1.25
      ) flags.push("mask_exceeds_prompt");
      properties.segmentation_quality_flags = flags;
    }
  }
  if (!hasModelContributions) {
    properties.model_contributions = legacyModelContributions(
      properties,
      maskFeatures,
      detectionFeatures,
    );
  }
}
