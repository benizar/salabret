/** Render recorded review rounds, participants and resolutions. */
import {byId} from '../panels/dom.js';
import {number, metric, tableHeader} from './widgets.js';

const workflowPanel = byId("workflow-panel");
const workflowStatus = byId("workflow-status");
const workflowMetrics = byId("workflow-metrics");
const workflowCollectionTable = byId("workflow-collection-table");
const workflowReviewerTable = byId("workflow-reviewer-table");
const workflowRoundTable = byId("workflow-round-table");
const workflowContributionSection = byId("workflow-contribution-section");
const workflowContributionTable = byId("workflow-contribution-table");
function roleSummary(roles) {
  const labels = { primary: "revisió", adjudicator: "adjudicació" };
  const entries = Object.entries(roles || {});
  if (!entries.length) return "—";
  return entries.map(([role, values]) => (
    `${labels[role] || role}: ${number(values.states?.submitted || 0)}/${number(values.total)}`
  )).join(" · ");
}

function decisionSummary(decisions) {
  const labels = { include: "inclou", remove: "descarta", uncertain: "dubte" };
  const entries = Object.entries(decisions || {});
  if (!entries.length) return "—";
  return entries.map(([decision, count]) => (
    `${labels[decision] || decision}: ${number(count)}`
  )).join(" · ");
}

function proposalSummary(proposals) {
  if (!proposals?.total) return "—";
  return `${number(proposals.total)} · ${number(proposals.edit)} edicions · ${number(proposals.new)} noves`;
}

function workflowStateSummary(states) {
  const labels = {
    awaiting_review: "sense iniciar",
    unclaimed: "sense assignar",
    finalized_before_pool: "resolta abans d’obrir la cua",
    waiting_for_peer: "esperant un altre dictamen",
    awaiting_resolution: "esperant resolució",
    awaiting_adjudication: "per adjudicar",
    awaiting_follow_up: "amb dubte",
    finalized_agreement: "acord",
    finalized_adjudication: "adjudicació",
    finalized_assigned: "resolta per la persona assignada",
  };
  const entries = Object.entries(states || {});
  if (!entries.length) return "—";
  return entries.map(([state, count]) => (
    `${labels[state] || state.replaceAll("_", " ")}: ${number(count)}`
  )).join(" · ");
}

export function renderWorkflow(workflow) {
  if (!workflow) {
    workflowPanel.hidden = true;
    workflowMetrics.replaceChildren();
    workflowCollectionTable.replaceChildren();
    workflowReviewerTable.replaceChildren();
    workflowRoundTable.replaceChildren();
    workflowContributionSection.hidden = true;
    workflowContributionTable.replaceChildren();
    return;
  }
  workflowPanel.hidden = false;
  workflowStatus.textContent = workflow.finalized_items === workflow.item_count
    ? "Finalitzat"
    : "En curs";
  workflowStatus.classList.toggle("unsaved", workflow.finalized_items !== workflow.item_count);
  const allReviewerPolicy = (workflow.collections || []).some(
    (collection) => collection.policy === "all_reviewers_independent",
  );
  const generousPolicy = (workflow.collections || []).some(collection => collection.policy === "generous");
  workflowMetrics.replaceChildren(
    metric(
      "Resultats finals",
      `${number(workflow.finalization_percent, 1)}%`,
      `${number(workflow.finalized_items)}/${number(workflow.item_count)} elements`,
      "blue",
    ),
    metric(
      "Revisions enviades",
      number(workflow.assignments.submitted),
      `${number(workflow.assignments.completion_percent, 1)}% de les accionables`,
    ),
    metric(
      "Revisions obertes",
      number(workflow.assignments.open),
      generousPolicy
        ? `${number(workflow.item_states.unclaimed || 0)} captures sense assignar`
        : `${number(workflow.item_states.waiting_for_peer || 0)} esperant un altre dictamen`,
      "amber",
    ),
    metric(
      "Discrepàncies",
      number(workflow.disagreements),
      allReviewerPolicy
        ? `${number(workflow.item_states.disagreement || 0)} sense majoria · ${number(workflow.outcomes.resolutions.adjudication || 0)} resoltes per majoria`
        : `${number(workflow.awaiting_adjudication)} pendents · ${number(workflow.outcomes.resolutions.adjudication || 0)} adjudicades`,
      workflow.disagreements ? "red" : "",
    ),
    metric(
      "Participants",
      number(workflow.assigned_reviewer_count),
      `${number(workflow.reviewer_count)} registrats`,
      "blue",
    ),
    metric(
      "Contribucions geomètriques",
      number(workflow.proposals?.materialized || 0),
      `${number(workflow.proposals?.total || 0)} propostes · ${number(workflow.proposals?.submitted || 0)} pendents`,
      "blue",
    ),
  );

  const collectionBody = document.createElement("tbody");
  const policyLabels = {
    distributed_independent: "Individual repartida",
    generous: "A estall",
    double_independent_adjudication: "Creuada",
    all_reviewers_independent: "Independent de tot l’equip",
  };
  (workflow.collections || []).forEach((collection) => {
    const row = document.createElement("tr");
    [
      collection.name,
      policyLabels[collection.policy] || collection.policy.replaceAll("_", " "),
      collection.item_count,
      `${number(collection.finalized_items)}/${number(collection.item_count)} (${number(collection.finalization_percent, 1)}%)`,
      `${number(collection.submitted)}/${number(collection.assignments)}`,
      workflowStateSummary(collection.states),
      proposalSummary(collection.proposals),
      collection.disagreements,
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    collectionBody.append(row);
  });
  workflowCollectionTable.replaceChildren(
    tableHeader(["Col·lecció", "Protocol", "Elements", "Finalitzats", "Enviaments", "Fases", "Propostes", "Discrepàncies"]),
    collectionBody,
  );

  const reviewerBody = document.createElement("tbody");
  (workflow.reviewers || []).forEach((reviewer) => {
    const row = document.createElement("tr");
    [
      reviewer.display_name,
      reviewer.active ? "Actiu" : "Inactiu",
      reviewer.assignments,
      reviewer.submitted,
      reviewer.open,
      decisionSummary(reviewer.decisions),
      proposalSummary(reviewer.proposals),
      reviewer.proposals?.materialized || 0,
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    reviewerBody.append(row);
  });
  workflowReviewerTable.replaceChildren(
    tableHeader(["Revisor", "Estat", "Assignacions", "Enviades", "Obertes", "Decisions", "Propostes", "Materialitzades"]),
    reviewerBody,
  );

  const collectionNames = Object.fromEntries(
    (workflow.collections || []).map((collection) => [collection.collection_id, collection.name]),
  );
  const roundBody = document.createElement("tbody");
  (workflow.rounds || []).forEach((round) => {
    const row = document.createElement("tr");
    [
      collectionNames[round.collection_id] || round.collection_id,
      round.round_no,
      round.kind === "initial" ? "Ronda independent" : "Revalidació geomètrica",
      round.item_count,
      `${number(round.submitted)}/${number(round.assignments)}`,
      round.open,
      round.outcomes,
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    roundBody.append(row);
  });
  workflowRoundTable.replaceChildren(
    tableHeader(["Col·lecció", "Ronda", "Tipus", "Elements", "Enviades", "Obertes", "Resultats"]),
    roundBody,
  );

  const proposalItems = workflow.proposal_items || [];
  workflowContributionSection.hidden = proposalItems.length === 0;
  const contributionBody = document.createElement("tbody");
  proposalItems.forEach((proposal) => {
    const row = document.createElement("tr");
    [
      proposal.reviewer_name,
      proposal.kind === "edit" ? "Edició" : "Màscara nova",
      proposal.source_item_id || "—",
      proposal.state,
      proposal.materialized_item_id || "—",
      proposal.materialized_item_version || "—",
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.append(cell);
    });
    contributionBody.append(row);
  });
  workflowContributionTable.replaceChildren(
    tableHeader(["Revisor", "Tipus", "Origen", "Estat", "Element resultant", "Versió"]),
    contributionBody,
  );
}
