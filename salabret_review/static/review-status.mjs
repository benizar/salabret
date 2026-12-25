import {metadata, propertyValues} from './model-evidence.mjs';
import {assignedReview} from './review-strategy.mjs';

const gradeColors = {
  green: "#2e7d32",
  orange: "#e69f00",
  red: "#c62828",
};
export const automaticReviewGrade = (properties) => {
  if (properties.automatic_review_grade) {
    return properties.automatic_review_grade;
  }
  const hasQualityWarning = propertyValues(
    properties.segmentation_quality_flags,
  ).length > 0;
  if (properties.automatic_consensus_grade === "green" && (
    Number(properties.validator_rejected_count || 0) > 0
    || hasQualityWarning
  )) return "orange";
  return properties.automatic_consensus_grade;
};
export const selectionColor = "#00C5FF";
export const humanReviewColors = {
  accepted: "#23724a",
  removed: "#A7352A",
  doubt: "#6F4B8B",
  edited: "#0072b2",
  manual: "#0072b2",
};
export const gradeColor = (properties, fallback) => (
  gradeColors[automaticReviewGrade(properties)] || fallback
);
export const humanReviewStatus = (properties) => {
  if (properties._review_workflow_policy) {
    if (properties._review_own_decision === "uncertain") return "doubt";
    if (properties._review_assignment_state === "assigned") return "pending";
    if (properties._review_own_decision === "include" && properties._review_manually_created) return "manual";
    if (assignedReview(properties._review_workflow_policy)
      && properties._review_own_decision === "include" && properties._review_geometry_edited) return "edited";
    return {
      include: "accepted",
      remove: "removed",
      uncertain: "doubt",
    }[properties._review_own_decision] || "pending";
  }
  if (properties._review_decision === "remove") return "removed";
  if (properties.review_follow_up) return "doubt";
  if (properties._review_state !== "reviewed") return "pending";
  if (properties._review_manually_created === true) return "manual";
  if (properties._review_geometry_edited === true) return "edited";
  return "accepted";
};
export const humanReviewLabel = (properties) => {
  if (properties._review_workflow_policy) {
    if (properties._review_own_decision === "uncertain") return "Marcada com a dubte per tu";
    if (properties._review_assignment_state === "assigned") {
      return "Pendent de la teua revisió";
    }
    return {
      include: "Acceptada per tu",
      remove: "Descartada per tu",
    }[properties._review_own_decision] || "Sense tasca oberta per a tu";
  }
  return ({
    removed: "descartada",
    doubt: `${properties._review_geometry_edited ? "dubte editat" : "pendent"} · ${{
      documentation: "documentació",
      fieldwork: "treball de camp",
      general: "revisió general",
    }[properties.review_follow_up] || "amb dubtes"}`,
    accepted: "acceptada",
    edited: "editada · acceptada",
    manual: "creada manualment · acceptada",
    pending: "pendent",
  })[humanReviewStatus(properties)];
};
export const automaticGradeLabel = (grade) => ({
  green: "Confiança alta",
  orange: "Confiança mitjana",
  red: "Confiança baixa",
})[grade] || "Sense confiança";

export function removalReasonLabel(reason) {
  if (reason.startsWith("other:")) return `Altre motiu:${reason.slice("other:".length)}`;
  const labels = {
    false_positive: "Fals positiu",
    duplicate: "Duplicada",
    valid_alternative: "Alternativa vàlida a la màscara triada",
    contaminated_capture: "Captura contaminada",
    incomplete_capture: "Captura incompleta",
    digitization_infeasible: "Digitalització inviable",
    incorrect_segmentation: "Segmentació incorrecta",
    split_undone: "Tall desfet",
    partial_installation: "Màscara incompleta",
    occluded_or_unclear: "Tapada o poc clara",
    outside_area_of_interest: "Fora de la zona d’interés",
    model_omitted: "Model omés de la revisió",
    other: "Altre motiu",
  };
  return Object.hasOwn(labels, reason) ? labels[reason] : reason;
}

export function normalizeLegacyAutomaticGrade(feature) {
  const properties = metadata(feature);
  if (
    properties.automatic_consensus_grade !== "red"
    || properties.automatic_acceptance_rule !== "owlv2_rejected"
  ) return;
  const positiveScore = Number(properties.validation_positive_score || 0);
  const minimumPositiveScore = Number(
    properties.validation_minimum_positive_score ?? 0.02,
  );
  if (positiveScore >= minimumPositiveScore) {
    properties.automatic_consensus_grade = "orange";
  }
}
