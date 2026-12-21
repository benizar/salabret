import {metadata, reviewModelLabel, modelList, propertyList, propertyValues, reviewModelLineage, reviewModelContributions, segmenterLabel} from './model-evidence.mjs';
import {automaticGradeLabel, automaticReviewGrade, humanReviewLabel, removalReasonLabel} from './review-status.mjs';

const retryLabels = {
  recovered: "Contorn de la repesca, amb un retall recentrat",
  no_replacement: "Retall de vora: la repesca conserva el fragment original",
  fragment_does_not_fit: "Retall de vora: el fragment no cap sencer en un xip recentrat",
  imagery_unavailable: "Retall de vora: no s’ha pogut obtindre un retall amb cobertura completa",
  inference_failed: "Retall de vora: no s’ha pogut completar la repesca",
};

/** Show only the evidence needed to make a review decision on the map. */
export function renderMaskInfo(target, item) {
  const properties = metadata(item);
  const status = document.createElement("p");
  status.className = "mask-info-status";
  status.textContent = `${humanReviewLabel(properties)} · ${automaticGradeLabel(automaticReviewGrade(properties))}`;

  const origin = document.createElement("p");
  const model = reviewModelLabel(properties.representative_prompt_model)
    || modelList(reviewModelLineage(properties))
    || segmenterLabel(properties.representative_segmenter);
  const score = formatReviewNumber(properties.representative_prompt_score, 3);
  origin.textContent = [
    properties._review_manually_created ? "Dibuix manual"
      : properties._review_geometry_edited ? "Editada manualment"
      : model || "Origen no registrat",
    score ? `Puntuació\u00a0${score}` : "",
  ].filter(Boolean).join(" · ");

  target.replaceChildren(status, origin);
  const retryLabel = retryLabels[properties.roi_retry?.status];
  if (retryLabel) {
    const note = document.createElement("p");
    note.textContent = retryLabel;
    target.append(note);
  }
  if (propertyValues(properties.segmentation_quality_flags).length) {
    const warning = document.createElement("p");
    warning.className = "mask-evidence-warning";
    warning.textContent = "Avís de qualitat de la geometria";
    target.append(warning);
  }
}

/** Present provenance and per-model evidence in the scrollable metadata panel. */
export function renderMaskEvidence(target, item) {
  const facts = target.querySelector("#mask-facts");
  const evidence = target.querySelector("#mask-model-details");
  facts.replaceChildren();
  evidence.replaceChildren();
  target.hidden = !item;
  if (!item) return;
  const properties = metadata(item);
  const area = formatReviewNumber(properties.area_m2, 2);
  const score = formatReviewNumber(properties.representative_prompt_score, 3);
  const model = properties._review_manually_created ? "Dibuix manual"
    : reviewModelLabel(properties.representative_prompt_model) || modelList(reviewModelLineage(properties));
  const warning = propertyValues(properties.segmentation_quality_flags).length
    ? "Avís de qualitat de la geometria" : "";
  const chipRefs = propertyValues(properties.source_chip_refs);
  const chips = chipRefs.length ? chipRefs : propertyValues(properties.chip_id);
  appendMetadataRows(facts, [
    ["ID", properties._review_item_id],
    [chips.length === 1 ? "Xip d’origen" : "Xips d’origen", chips],
    ["Model", model],
    ["Àrea", area && `${area} m²`],
    ["Puntuació", score],
    ["Grau", automaticGradeLabel(automaticReviewGrade(properties))],
    ["Qualitat", warning],
    ["Repesca de vora", retryLabels[properties.roi_retry?.status]],
    ["Llavor derivada", properties.roi_retry?.retry_id],
    ["Fragments originals", properties.roi_retry?.source_mask_ids],
  ]);

  const geometry = document.createElement("section");
  const geometryTitle = document.createElement("h4");
  geometryTitle.textContent = properties._review_geometry_edited
    ? "Origen de la geometria automàtica"
    : "Geometria representativa";
  const representativeModel = properties.representative_prompt_model;
  const geometryText = document.createElement("p");
  geometryText.textContent = representativeModel
    ? `${segmenterLabel(properties.representative_segmenter) || "Segmentador no registrat"} a partir de la proposta de ${modelList([representativeModel])}.`
    : "La procedència exacta del representant no està disponible en aquest paquet.";
  geometry.append(geometryTitle, geometryText);
  const geometryWarnings = propertyValues(
    properties.segmentation_quality_flags,
  );
  if (geometryWarnings.length) {
    const warning = document.createElement("small");
    warning.className = "mask-evidence-warning";
    warning.textContent = "Avís: la màscara SAM2 ix massa de la caixa usada com a prompt.";
    geometry.append(warning);
  }
  evidence.append(geometry);

  const contributions = reviewModelContributions(properties);
  if (contributions.length) {
    const section = document.createElement("section");
    const heading = document.createElement("h4");
    heading.textContent = "Lectura per model";
    const rows = document.createElement("div");
    const roleLabels = {
      representative_geometry: "representant retingut",
      proposal: "proposta geomètrica",
      consensus_support: "suport de consens",
      validator: "validació",
    };
    contributions.forEach((contribution) => {
      const card = document.createElement("article");
      card.className = "mask-evidence-model";
      const model = document.createElement("strong");
      model.textContent = reviewModelLabel(contribution.model);
      const roles = document.createElement("span");
      roles.className = "mask-evidence-role";
      roles.textContent = propertyValues(contribution.roles)
        .map((role) => roleLabels[role] || role).join(" · ");
      const details = document.createElement("dl");
      const values = [
        ["Classe", propertyList(contribution.labels)],
        ["Puntuació", propertyValues(contribution.scores)
          .map((value) => formatReviewNumber(value, 3)).filter(Boolean).join(" · ")],
        ["Segmentació", propertyValues(contribution.segmenters)
          .map(segmenterLabel).join(", ")],
        ["Màscares", propertyList(contribution.mask_ids)],
        ["Validació", [
          Number(contribution.validator_accepted_count || 0)
            ? `${contribution.validator_accepted_count} positives`
            : "",
          Number(contribution.validator_rejected_count || 0)
            ? `${contribution.validator_rejected_count} negatives`
            : "",
          propertyList(contribution.validator_positive_labels),
          propertyList(contribution.validator_negative_labels),
        ].filter(Boolean).join(" · ")],
      ];
      appendMetadataRows(details, values);
      card.append(model, roles, details);
      rows.append(card);
    });
    section.append(heading, rows);
    evidence.append(section);
  }

  const consensus = document.createElement("section");
  const consensusTitle = document.createElement("h4");
  consensusTitle.textContent = "Consens automàtic";
  const consensusText = document.createElement("p");
  const consensusGrade = properties.automatic_consensus_grade;
  const reviewGrade = automaticReviewGrade(properties);
  const accepted = properties.accepted_source_count;
  const rejected = properties.rejected_source_count;
  consensusText.textContent = [
    consensusGrade && `Acord: ${automaticGradeLabel(consensusGrade)}`,
    reviewGrade && reviewGrade !== consensusGrade && `Revisió: ${automaticGradeLabel(reviewGrade)}`,
    (accepted != null || rejected != null) && `Fonts: ${accepted ?? 0} acceptades, ${rejected ?? 0} rebutjades`,
  ].filter(Boolean).join(" · ") || "Sense consens registrat.";
  const note = document.createElement("small");
  note.textContent = Number(properties.source_mask_count || 0) > 1
    ? "La deduplicació conserva un representant; no uneix les geometries font."
    : "La geometria correspon a una única màscara font.";
  consensus.append(consensusTitle, consensusText, note);
  evidence.append(consensus);
}

function formatReviewNumber(value, digits) {
  return value == null || value === "" || !Number.isFinite(Number(value)) ? ""
    : Number(value).toLocaleString("ca", { maximumFractionDigits: digits });
}

function appendMetadataRows(target, entries) {
  for (const [label, value] of entries) {
    if (value == null || value === "" || (Array.isArray(value) && !value.length)) continue;
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = Array.isArray(value)
      ? value.map(window.SalabretReviewLogic.metadataValue).join(" · ")
      : window.SalabretReviewLogic.metadataValue(value);
    target.append(term, description);
  }
}

export function renderMaskSummary(target, item) {
  target.replaceChildren();
  const properties = metadata(item);
  const generators = reviewModelLineage(properties);
  const score = formatReviewNumber(properties.representative_prompt_score, 3);
  const area = formatReviewNumber(properties.area_m2, 2);
  const retryLabel = retryLabels[properties.roi_retry?.status];
  const values = item ? {
    "Model de màscara": properties._review_manually_created
      ? "Creació manual" : modelList(generators) || "No registrat",
    Segmentació: properties._review_manually_created ? "Dibuix manual"
      : segmenterLabel(properties.representative_segmenter)
        || propertyValues(properties.segmenters).map(segmenterLabel).join(", ")
        || "No registrada",
    Àrea: area ? `${area} m²` : "No registrada",
    "Puntuació": score || "No registrada",
    Confiança: automaticGradeLabel(automaticReviewGrade(properties)),
    Revisió: humanReviewLabel(properties),
    ...(retryLabel ? {Repesca: retryLabel} : {}),
    ...(properties._review_workflow_policy ? {
      [properties._review_own_decision ? 'Decisió registrada per' : 'Tasca assignada a']: properties._review_reviewer_name,
      Ronda: properties._review_round_no,
    } : {}),
    ID: properties._review_item_id,
  } : { Estat: "Selecciona una màscara" };
  Object.entries(values).forEach(([label, value]) => {
    const row = document.createElement("tr");
    const heading = document.createElement("th");
    const cell = document.createElement("td");
    heading.scope = "row";
    heading.textContent = label;
    cell.textContent = value;
    row.append(heading, cell);
    target.append(row);
  });
}

export function renderMetadataDetails(target, properties) {
  target.replaceChildren();
  const evidenceValues = Object.fromEntries(
    Object.entries(properties).filter(([key]) => (
      !key.startsWith("_review_") && key !== "model_contributions"
    )),
  );
  const detailValues = {
    ID: properties._review_item_id,
    Font: properties._review_source_id || "manual",
    Versió: properties._review_version,
    Motiu: (properties._review_own_removal_reason || properties._review_removal_reason || "")
      .split(";").map((reason) => removalReasonLabel(reason.trim())).join("; "),
    ...(properties._review_workflow_policy ? {
      Revisor: properties._review_reviewer_name,
      Ronda: properties._review_round_no,
      "Estat de la teua tasca": humanReviewLabel(properties),
    } : {}),
    ...evidenceValues,
  };
  appendMetadataRows(target, Object.entries(detailValues));
}
