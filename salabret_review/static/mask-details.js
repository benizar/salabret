import {metadata, reviewModelLabel, modelList, propertyList, propertyValues, reviewModelLineage, reviewModelContributions, segmenterLabel} from './model-evidence.mjs';
import {automaticGradeLabel, automaticReviewGrade, humanReviewLabel} from './review-status.mjs';

export function reviewMaskPopup(feature) {
  const properties = metadata(feature);
  const root = document.createElement("article");
  root.className = "review-mask-popup";
  const title = document.createElement("h3");
  title.textContent = properties._review_item_id || "Màscara";
  root.append(title);

  const geometry = document.createElement("section");
  geometry.className = "review-mask-popup-geometry";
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
    warning.className = "review-mask-popup-provenance-warning";
    warning.textContent = "Avís: la màscara SAM2 ix massa de la caixa usada com a prompt.";
    geometry.append(warning);
  }
  root.append(geometry);

  const contributions = reviewModelContributions(properties);
  if (contributions.length) {
    const section = document.createElement("section");
    const heading = document.createElement("h4");
    heading.textContent = "Lectura per model";
    const rows = document.createElement("div");
    rows.className = "review-mask-popup-models";
    const roleLabels = {
      representative_geometry: "representant retingut",
      proposal: "proposta geomètrica",
      consensus_support: "suport de consens",
      validator: "validació",
    };
    contributions.forEach((contribution) => {
      const card = document.createElement("article");
      card.className = `review-mask-popup-model${
        contribution.roles?.includes("representative_geometry")
          ? " is-representative"
          : ""
      }`;
      const model = document.createElement("strong");
      model.textContent = reviewModelLabel(contribution.model);
      const roles = document.createElement("span");
      roles.className = "review-mask-popup-role";
      roles.textContent = propertyValues(contribution.roles)
        .map((role) => roleLabels[role] || role).join(" · ");
      const details = document.createElement("dl");
      const values = [
        ["Classe", propertyList(contribution.labels)],
        ["Score", propertyValues(contribution.scores)
          .map((score) => Number(score).toFixed(3)).join(", ")],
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
      ].filter(([, value]) => value);
      values.forEach(([label, value]) => {
        const term = document.createElement("dt");
        const description = document.createElement("dd");
        term.textContent = label;
        description.textContent = value;
        details.append(term, description);
      });
      card.append(model, roles, details);
      rows.append(card);
    });
    section.append(heading, rows);
    root.append(section);
  }

  const consensus = document.createElement("section");
  consensus.className = "review-mask-popup-consensus";
  const consensusTitle = document.createElement("h4");
  consensusTitle.textContent = "Consens automàtic";
  const consensusText = document.createElement("p");
  consensusText.textContent = [
    `Acord: ${automaticGradeLabel(properties.automatic_consensus_grade)}`,
    `Revisió: ${automaticGradeLabel(automaticReviewGrade(properties))}`,
    `${Number(properties.accepted_source_count || 0)} fonts acceptades`,
    `${Number(properties.rejected_source_count || 0)} fonts rebutjades`,
    modelList(properties.source_models),
  ].filter(Boolean).join(" · ");
  const note = document.createElement("small");
  note.textContent = Number(properties.source_mask_count || 0) > 1
    ? "La deduplicació conserva un representant; no uneix les geometries font."
    : "La geometria correspon a una única màscara font.";
  consensus.append(consensusTitle, consensusText, note);
  root.append(consensus);
  return root;
}
export function renderMaskSummary(target, item) {
  target.replaceChildren();
  const properties = metadata(item);
  const generators = reviewModelLineage(properties);
  const score = properties.representative_prompt_score;
  const area = properties.area_m2;
  const values = item ? {
    "Model de màscara": properties._review_manually_created
      ? "Creació manual" : modelList(generators) || "No registrat",
    Segmentació: properties._review_manually_created ? "Dibuix manual"
      : segmenterLabel(properties.representative_segmenter)
        || propertyValues(properties.segmenters).map(segmenterLabel).join(", ")
        || "No registrada",
    Àrea: area != null && Number.isFinite(Number(area))
      ? `${Number(area).toLocaleString("ca", { maximumFractionDigits: 2 })} m²` : "No registrada",
    "Score proposta": score != null && Number.isFinite(Number(score))
      ? Number(score).toLocaleString("ca", { maximumFractionDigits: 3 }) : "No registrat",
    Confiança: automaticGradeLabel(automaticReviewGrade(properties)),
    Revisió: humanReviewLabel(properties),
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
    Source: properties._review_source_id || "manual",
    Version: properties._review_version,
    Reason: properties._review_removal_reason || "",
    ...(properties._review_workflow_policy ? {
      Revisor: properties._review_reviewer_name,
      Ronda: properties._review_round_no,
      "Estat de la teua tasca": humanReviewLabel(properties),
      "La teua decisió": properties._review_own_decision || "",
    } : {}),
    ...evidenceValues,
  };
  Object.entries(detailValues).forEach(([label, value]) => {
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = window.SalabretReviewLogic.metadataValue(value);
    target.append(term, description);
  });
}
