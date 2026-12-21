import {gradeColor} from './review-status.mjs';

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
