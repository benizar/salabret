/** Render agreement between proposal models and supporting evidence. */
import {byId} from '../panels/dom.js';
import {number, metric, tableHeader} from './widgets.js';

const consensusPanel = byId("consensus-panel");
const consensusMethod = byId("consensus-method");
const consensusMetrics = byId("consensus-metrics");
const consensusSupportTable = byId("consensus-support-table");
const consensusCombinationTable = byId("consensus-combination-table");
const reviewSupportTable = byId("review-support-table");
export function renderConsensus(consensus) {
  if (!consensus) {
    consensusPanel.hidden = true;
    consensusMethod.replaceChildren();
    consensusMetrics.replaceChildren();
    consensusSupportTable.replaceChildren();
    consensusCombinationTable.replaceChildren();
    reviewSupportTable.replaceChildren();
    return;
  }
  consensusPanel.hidden = false;
  const agreement = consensus.agreement || {};
  const roles = consensus.model_roles || {};
  const method = document.createElement("p");
  method.textContent = [
    agreement.strategy ? `estratègia: ${agreement.strategy.replaceAll("_", " ")}` : null,
    agreement.min_models == null ? null : `mínim: ${number(agreement.min_models)} models`,
    agreement.iou_threshold == null ? null : `IoU: ${number(agreement.iou_threshold, 2)}`,
    agreement.strong_iou_threshold == null ? null : `IoU fort: ${number(agreement.strong_iou_threshold, 2)}`,
    agreement.iom_threshold == null ? null : `IoM: ${number(agreement.iom_threshold, 2)}`,
    agreement.max_centroid_distance_m == null ? null : `distància: ${number(agreement.max_centroid_distance_m, 1)} m`,
  ].filter(Boolean).join(" · ");
  const modelRoles = document.createElement("p");
  modelRoles.textContent = [
    roles.proposal?.length ? `propositius: ${roles.proposal.join(" + ")}` : null,
    roles.evidence?.length ? `evidència: ${roles.evidence.join(" + ")}` : null,
    roles.validator?.length ? `validadors: ${roles.validator.join(" + ")}` : null,
  ].filter(Boolean).join(" · ");
  consensusMethod.replaceChildren(method, modelRoles);
  consensusMetrics.replaceChildren(
    metric("Candidats", number(consensus.candidate_count), "abans de segmentar"),
    metric(
      "Consens creuat",
      `${number(consensus.cross_model_percent, 1)}%`,
      `${number(consensus.cross_model_count)} candidats`,
      "blue",
    ),
    metric(
      "Mediana de l’IoU mitjà",
      number(consensus.mean_iou?.median, 3),
      "mediana dels candidats amb consens",
      "blue",
    ),
    metric(
      "IoM màxim",
      number(consensus.max_iom?.median, 3),
      "mediana dels candidats amb consens",
    ),
    metric(
      "Acceptats automàticament",
      number(consensus.accepted_count),
      `${number(consensus.accepted_percent, 1)}% dels candidats`,
    ),
    metric(
      "Acceptats amb un model",
      number(consensus.single_model_accepted),
      "per la política del model",
      "amber",
    ),
  );

  const supportBody = document.createElement("tbody");
  (consensus.by_model_count || []).forEach((support) => {
    const row = document.createElement("tr");
    [support.model_count, support.candidates, support.accepted].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = number(value);
      row.append(cell);
    });
    supportBody.append(row);
  });
  consensusSupportTable.replaceChildren(
    tableHeader(["Models", "Candidats", "Acceptats"]),
    supportBody,
  );

  const reviewBody = document.createElement("tbody");
  (consensus.review_items_by_proposal_model_count || []).forEach((support) => {
    const row = document.createElement("tr");
    [
      support.model_count,
      support.total,
      support.accepted,
      support.removed,
      support.pending,
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = number(value);
      row.append(cell);
    });
    reviewBody.append(row);
  });
  reviewSupportTable.replaceChildren(
    tableHeader(["Models propositius", "Revisables", "Acceptats", "Descartats", "Pendents"]),
    reviewBody,
  );

  const combinationBody = document.createElement("tbody");
  (consensus.combinations || []).forEach((combination) => {
    const row = document.createElement("tr");
    [
      combination.models.join(" + ") || "Sense lineage",
      combination.candidates,
      combination.accepted,
      combination.mean_iou?.median == null ? "—" : number(combination.mean_iou.median, 3),
      combination.max_iom?.median == null ? "—" : number(combination.max_iom.median, 3),
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    combinationBody.append(row);
  });
  consensusCombinationTable.replaceChildren(
    tableHeader(["Models i evidències", "Candidats", "Acceptats", "IoU mediana", "IoM mediana"]),
    combinationBody,
  );
}
