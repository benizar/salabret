import {gradeColor} from './review-status.mjs';

export const chipColors = ["#0072B2", "#E69F00", "#009E73", "#CC79A7"];
export function evidenceStyle(layer, feature, chipColorById, {maskFill, contextLine}) {
  const properties = feature.properties || {};
  const chipColor = chipColors[
    (chipColorById.get(properties.chip_id) || 0) % chipColors.length
  ];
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
    chip_bounds: {
      color: chipColor, weight: 2.4, dashArray: "8 5",
      fillColor: chipColor, fillOpacity: 0.14, opacity: 1,
      className: "evidence-chip",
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
  return [
    layer,
    properties.model,
    properties.label,
    properties.validation_status,
    properties.detection_id || properties.mask_id || properties.consensus_id
      || properties.context_id || properties.building_id
      || properties.installation_id,
  ].filter(Boolean).join(" · ");
}

export function chipLabel(feature) {
  return String(feature.properties?.chip_id || "xip")
    .replace(/^chip-/i, "")
    .toUpperCase()
    .replaceAll("-", " ");
}

export function evidencePopup(feature) {
  const list = document.createElement("dl");
  Object.entries(feature.properties || {}).forEach(([key, value]) => {
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = key;
    description.textContent = value === null ? "" : String(value);
    list.append(term, description);
  });
  return list;
}
