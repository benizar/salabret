import {number, metric, dataList} from './statistics/widgets.js';
import {renderGrades, renderProvenance, renderModels, clearEvidenceTables} from './statistics/evidence-tables.js';
import {durationProjectionPanel} from './statistics/duration.js';
import {renderWorkflow} from './statistics/review-workflow.js';
import {renderConsensus} from './statistics/consensus.js';
import {renderComparison} from './statistics/comparison.js';
import {renderReviewCharts, clearReviewCharts} from './statistics/review-charts.js';
import {byId, replaceOptions} from './panels/dom.js';
import {removalReasonLabel} from '/static/review-status.mjs';
(() => {
  "use strict";

  const durationPanel = durationProjectionPanel(window.SalabretAnalysisLogic);
  const analysisPage = document.querySelector(".analysis-page");
  byId('analysis-panes').onclick = event => {
    const selected = event.target.closest('button[data-pane]'); if (!selected) return;
    analysisPage.dataset.pane = selected.dataset.pane;
    byId('analysis-panes').querySelectorAll('button').forEach(button => button.setAttribute('aria-pressed',String(button === selected)));
  };
  const projectSelect = byId("project");
  const compareWorkspaceSelect = byId("compare-workspace");
  const metrics = byId("metrics");
  const runData = byId("run-data");
  const experimentData = byId("experiment-data");
  const outputData = byId("output-data");
  const hardwareData = byId("hardware-data");
  const auditData = byId("audit-data");
  const reasons = byId("reasons");
  const message = byId("analysis-message");
  const interpretationNotice = byId("interpretation-notice");
  let activeWorkspace = null;
  let loadController = null;
  let loadSequence = 0;

  async function request(url, options = {}) {
    const headers = options.method === 'POST' ? await window.SalabretSession.headers(projectSelect.value) : {};
    const response = await fetch(url, {...options,headers});
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }
    return response.json();
  }

  function renderInterpretation(data) {
    if (data.summary.total === 0) {
      interpretationNotice.hidden = false;
      interpretationNotice.className = 'analysis-notice ok';
      interpretationNotice.textContent = 'La inferència ha acabat sense màscares candidates. No hi ha cap decisió de revisió pendent.';
      return;
    }
    const reviewed = Number(data.summary.reviewed_percent || 0);
    interpretationNotice.hidden = false;
    interpretationNotice.className = `analysis-notice ${reviewed < 100 ? "warning" : "ok"}`;
    interpretationNotice.textContent = reviewed < 100
      ? `Només s’ha revisat el ${number(reviewed, 1)}% del resultat. Les distribucions són descriptives i encara no permeten concloure quin model funciona millor.`
      : "S’han revisat totes les màscares. Les diferències descriuen aquesta mostra; per mesurar la precisió o la sensibilitat cal una referència independent.";
  }

  function render(data) {
    const summary = data.summary;
    metrics.replaceChildren(
      metric("Revisables", number(summary.total), "màscares del resultat"),
      metric("Revisades", `${number(summary.reviewed_percent, 1)}%`, `${summary.accepted + summary.removed} decisions`, "blue"),
      metric("Acceptades", number(summary.accepted), "incloses", "blue"),
      metric("Descartades", number(summary.removed), "excloses", "red"),
      metric("Pendents", number(summary.pending), "per decidir", "amber"),
      metric("Editades", number(summary.edited), "geometria modificada", "blue"),
      metric("Manuals", number(summary.manual), "creades per l'usuari", "blue"),
      metric("Dubtes", number(summary.follow_up), "seguiment", "amber"),
      metric(
        "Àrea acceptada",
        number(summary.accepted_area_m2, 1),
        `m² · àrea coneguda en ${summary.accepted_area_known_count}/${summary.accepted}`,
      ),
    );
    renderInterpretation(data);
    renderConsensus(data.model_consensus);
    renderReviewCharts(data);
    renderProvenance(data.provenance);
    renderGrades(data.automatic_grades);
    renderModels(data.performance);
    durationPanel.render(data.duration_projection);
    renderWorkflow(data.review_workflow);
    dataList(runData, data.run);
    dataList(experimentData, data.experiment);
    dataList(outputData, data.outputs?.counts || {});
    dataList(hardwareData, data.hardware);
    dataList(auditData, {
      events: data.audit.event_count,
      first_event: data.audit.first_event_at,
      last_event: data.audit.last_event_at,
      ...data.audit.action_counts,
    });
    const removalCounts = new Map();
    for (const [reason, count] of Object.entries(data.removal_reasons || {})) {
      const label = removalReasonLabel(reason);
      removalCounts.set(label, (removalCounts.get(label) || 0) + count);
    }
    dataList(reasons, Object.fromEntries(removalCounts), "Encara no hi ha descarts");
  }

  function clearAnalysis(text) {
    metrics.replaceChildren();
    clearReviewCharts();
    clearEvidenceTables();
    renderConsensus(null);
    renderWorkflow(null);
    durationPanel.clear();
    [runData, experimentData, outputData, hardwareData, auditData, reasons].forEach((element) => (
      element.replaceChildren()
    ));
    interpretationNotice.hidden = true;
    renderComparison(null, null);
    message.textContent = text;
  }

  async function loadStatistics() {
    if (!activeWorkspace) return;
    const projectKey = projectSelect.value;
    const workspaceId = activeWorkspace.workspace_id;
    const comparisonId = compareWorkspaceSelect.value === workspaceId
      ? ""
      : compareWorkspaceSelect.value;
    if (!comparisonId && compareWorkspaceSelect.value === workspaceId) {
      compareWorkspaceSelect.value = "";
    }
    loadController?.abort();
    loadController = new AbortController();
    const sequence = ++loadSequence;
    analysisPage.setAttribute("aria-busy", "true");
    clearAnalysis("Calculant les mètriques del resultat en lectura…");
    try {
      const [data, comparison] = await Promise.all([
        request(
          `/api/control/workspaces/${encodeURIComponent(workspaceId)}/statistics`,
          { method:'POST', signal: loadController.signal },
        ),
        comparisonId
          ? request(
            `/api/control/workspaces/${encodeURIComponent(comparisonId)}/statistics`,
            { signal: loadController.signal },
          )
          : Promise.resolve(null),
      ]);
      if (sequence !== loadSequence) return;
      render(data);
      renderComparison(data, comparison);
      message.textContent = "";
      await window.SalabretFlow.refresh();
      const url = new URL(window.location.href);
      url.searchParams.set("project", projectKey);
      url.searchParams.set('workspace', workspaceId);
      if (comparisonId) url.searchParams.set("compare", comparisonId);
      else url.searchParams.delete("compare");
      window.history.replaceState(null, "", url);
    } catch (error) {
      if (error.name !== "AbortError" && sequence === loadSequence) {
        clearAnalysis(error.message);
      }
    } finally {
      if (sequence === loadSequence) analysisPage.setAttribute("aria-busy", "false");
    }
  }

  compareWorkspaceSelect.addEventListener("change", loadStatistics);

  window.SalabretFlow.open().then(async state => {
    if (!state?.analysis) { clearAnalysis(state?.reasons?.analysis || 'No s’ha pogut obrir l’anàlisi.'); return; }
    const options = await request('/api/control/analysis-options');
    activeWorkspace = {workspace_id:state.workspace_id};
    projectSelect.replaceChildren(new Option(state.project_name,state.project));
    replaceOptions(compareWorkspaceSelect, [{value:'',label:'Sense comparació'}, ...options.filter(o => o.workspace_id !== state.workspace_id)
      .map(o => ({value:o.workspace_id,label:o.label}))], new URLSearchParams(location.search).get('compare') || '');
    await loadStatistics();
  }).catch((error) => clearAnalysis(error.message));
})();
