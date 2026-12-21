import {gradeColor} from './review-status.mjs';
import {reviewModelLabel} from './model-evidence.mjs';

const evidenceNames = {
  source_seeds: "Llavor de la font",
  origins: "Llavor de l’eixida",
  roi_bounds: "Calada (ROI)",
  chip_bounds: "Xip",
  roi_retry_seeds: "Llavor de repesca",
  roi_retry_fragments: "Fragment original de vora",
  cadastral_parcels: "Geometria d’agrupació",
  candidate_buildings: "Edifici candidat",
  spatial_context: "Entorn espacial",
  detections: "Detecció",
  proposal_masks: "Màscara de proposta",
  consensus: "Caixa de consens",
  masks: "Màscara final",
  sample_installations: "Instal·lació de la mostra",
  installations: "Instal·lació original",
};

export function evidenceStyle(layer, feature, {maskFill, contextLine}) {
  const properties = feature.properties || {};
  const styles = {
    cadastral_parcels: {
      color: contextLine, weight: 3, dashArray: "10 5",
      fillColor: contextLine, fillOpacity: 0.08, className: "evidence-parcel",
    },
    candidate_buildings: {
      color: "#fffdf7", weight: 2.4, dashArray: "4 3",
      fillColor: "#3b3024", fillOpacity: 0.12, className: "evidence-building",
    },
    spatial_context: {
      color: contextLine, weight: 2.5, dashArray: "6 4",
      fillColor: contextLine, fillOpacity: 0.10, className: "evidence-context",
    },
    detections: {
      color: gradeColor(properties, "#dc7b24"),
      weight: 2.4,
      fillOpacity: properties.automatic_consensus_grade ? 0.12 : 0.02,
      className: "evidence-vector",
    },
    consensus: {
      color: gradeColor(properties, "#315eaa"),
      weight: 2.4,
      dashArray: "7 4",
      fillOpacity: properties.automatic_consensus_grade ? 0.16 : 0.03,
      className: "evidence-vector",
    },
    masks: {
      color: gradeColor(properties, maskFill), fillColor:maskFill, weight: 2.5,
      fillOpacity: 0.20, className: "evidence-vector",
    },
    roi_retry_fragments: {
      color: "#e5a56a", weight: 2.5, dashArray: "5 4",
      fillOpacity: 0.06, className: "evidence-vector",
    },
    sample_installations: {
      color: "#704e9b", weight: 2.5, fillOpacity: 0.10,
      className: "evidence-vector",
    },
    installations: {
      color: "#f5f2e9", weight: 2.5, dashArray: "3 3",
      fillColor: "#303b44", fillOpacity: 0.10,
      className: "evidence-installation",
    },
  };
  if (layer === "proposal_masks") {
    const status = properties.validation_status;
    return {
      color: gradeColor(
        properties,
        status === "accepted" ? "#2d8a57" : status === "rejected" ? "#b2483d" : "#8b6f27",
      ),
      weight: 2.5,
      fillColor: maskFill,
      fillOpacity: 0.14,
      className: "evidence-vector",
    };
  }
  return styles[layer] || { color: "#59636b", weight: 1, fillOpacity: 0.05 };
}

export function evidenceLabel(layer, feature) {
  const properties = feature.properties || {};
  const validationLabels = { accepted: "Validada", rejected: "Rebutjada", pending: "Pendent" };
  return [
    evidenceNames[layer] || layer,
    reviewModelLabel(properties.model),
    properties.label,
    validationLabels[properties.validation_status] || properties.validation_status,
    properties.detection_id || properties.mask_id || properties.consensus_id
      || properties.context_id || properties.building_id
       || properties.installation_id || properties.retry_id,
  ].filter(Boolean).join(" · ");
}

/** Present the recorded attributes of a selected evidence feature. */
export function evidencePopup(feature) {
  const properties = feature.properties || {};
  const list = document.createElement("dl");
  list.className = "evidence-fields";
  for (const [key, value] of Object.entries(properties)) {
    if (value == null || value === "") continue;
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = key;
    description.textContent = String(value);
    list.append(term, description);
  }
  return list;
}
