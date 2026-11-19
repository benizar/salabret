(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const analysisLogic = window.SalabretAnalysisLogic;
  const svgNamespace = "http://www.w3.org/2000/svg";
  function iconElement(name) {
    const icon = document.createElementNS(svgNamespace, "svg");
    icon.classList.add("ui-icon");
    icon.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(svgNamespace, "use");
    use.setAttribute("href", `#icon-${name}`);
    icon.append(use);
    return icon;
  }

  function setIconLabel(element, name, label) {
    element.classList.add("button-with-icon");
    const text = document.createElement("span");
    text.textContent = label;
    element.replaceChildren(iconElement(name), text);
    return element;
  }

  const analysisPage = document.querySelector(".analysis-page");
  const projectSelect = byId("project");
  const compareWorkspaceSelect = byId("compare-workspace");
  const metrics = byId("metrics");
  const gradeTable = byId("grade-table");
  const provenanceTable = byId("provenance-table");
  const modelTable = byId("model-table");
  const confidencePlots = byId("confidence-plots");
  const runData = byId("run-data");
  const experimentData = byId("experiment-data");
  const outputData = byId("output-data");
  const hardwareData = byId("hardware-data");
  const auditData = byId("audit-data");
  const reasons = byId("reasons");
  const message = byId("analysis-message");
  const openReview = byId("open-review");
  const openExecution = byId("open-execution");
  const interpretationNotice = byId("interpretation-notice");
  const comparisonPanel = byId("comparison-panel");
  const comparisonStatus = byId("comparison-status");
  const comparisonExplanation = byId("comparison-explanation");
  const comparisonTable = byId("comparison-table");
  const workflowPanel = byId("workflow-panel");
  const workflowStatus = byId("workflow-status");
  const workflowMetrics = byId("workflow-metrics");
  const workflowCollectionTable = byId("workflow-collection-table");
  const workflowReviewerTable = byId("workflow-reviewer-table");
  const workflowRoundTable = byId("workflow-round-table");
  const workflowContributionSection = byId("workflow-contribution-section");
  const workflowContributionTable = byId("workflow-contribution-table");
  const consensusPanel = byId("consensus-panel");
  const consensusMethod = byId("consensus-method");
  const consensusMetrics = byId("consensus-metrics");
  const consensusSupportTable = byId("consensus-support-table");
  const consensusCombinationTable = byId("consensus-combination-table");
  const reviewSupportTable = byId("review-support-table");
  const durationProjectionPanel = byId("duration-projection-panel");
  const durationProjectionStatus = byId("duration-projection-status");
  const durationProjectionMethod = byId("duration-projection-method");
  const durationProjectionPresets = byId("duration-projection-presets");
  const durationProjectionSeedCount = byId("duration-projection-seed-count");
  const durationProjectionCustomOutput = byId("duration-projection-custom-output");
  const durationProjectionContext = byId("duration-projection-context");
  const durationProjectionWarning = byId("duration-projection-warning");
  let groups = [];
  let activeWorkspace = null;
  let activeDurationProjection = null;
  let loadController = null;
  let loadSequence = 0;

  async function request(url, options = {}) {
    const response = await fetch(url, options);
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }
    return response.json();
  }

  const number = (value, digits = 0) => (
    value == null ? "Sense dades" : Number(value).toLocaleString("ca-ES", {
      maximumFractionDigits: digits,
    })
  );

  function replaceOptions(element, values, selected = "") {
    element.replaceChildren(...values.map(({ value, label }) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      option.selected = value === selected;
      return option;
    }));
  }

  function metric(label, value, note, tone = "") {
    const card = document.createElement("article");
    card.className = `metric ${tone}`.trim();
    const name = document.createElement("span");
    name.className = "field-heading-with-icon";
    name.append(iconElement("analysis"), document.createTextNode(label));
    const amount = document.createElement("strong");
    amount.textContent = value;
    const context = document.createElement("small");
    context.textContent = note;
    card.append(name, amount, context);
    return card;
  }

  function byteSize(value) {
    const bytes = Number(value);
    if (!Number.isFinite(bytes) || bytes < 0) return "—";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let amount = bytes;
    let unit = 0;
    while (amount >= 1024 && unit < units.length - 1) {
      amount /= 1024;
      unit += 1;
    }
    return `${amount.toLocaleString("ca-ES", { maximumFractionDigits: amount < 10 ? 2 : 1 })} ${units[unit]}`;
  }

  function displayValue(value, key = "") {
    if (value == null || value === "") return "—";
    if (Array.isArray(value)) return value.map((item) => displayValue(item, key)).join(" · ");
    if (typeof value === "object") return Object.entries(value).map(([childKey, item]) => (
      `${childKey.replaceAll("_", " ")}: ${displayValue(item, childKey)}`
    )).join(" · ");
    if (typeof value === "number" && key.endsWith("_bytes")) return byteSize(value);
    if (typeof value === "number") return number(value, 2);
    return String(value);
  }

  function dataList(element, values, empty = "Sense dades") {
    const entries = Object.entries(values || {});
    if (!entries.length) {
      const placeholder = document.createElement("div");
      const term = document.createElement("dt");
      term.textContent = empty;
      placeholder.append(term);
      element.replaceChildren(placeholder);
      return;
    }
    element.replaceChildren(...entries.map(([key, value]) => {
      const row = document.createElement("div");
      const term = document.createElement("dt");
      term.textContent = key.replaceAll("_", " ");
      const detail = document.createElement("dd");
      detail.className = "compact-data-value";
      const fullValue = displayValue(value, key);
      const fingerprint = typeof value === "string" && value.length >= 32 && (
        key.includes("sha256") || key.includes("revision") || /^[a-f\d]+$/i.test(value)
      );
      const text = document.createElement("span");
      text.className = "compact-data-text";
      text.textContent = fingerprint
        ? `${fullValue.slice(0, 12)}…${fullValue.slice(-8)}`
        : fullValue;
      text.title = fullValue;
      detail.append(text);
      if (fingerprint) {
        const copy = document.createElement("button");
        copy.className = "copy-data-value";
        copy.type = "button";
        copy.title = "Copia el valor complet";
        copy.setAttribute("aria-label", `Copia ${key.replaceAll("_", " ")}`);
        setIconLabel(copy, "duplicate", "Copia");
        copy.addEventListener("click", async () => {
          await navigator.clipboard.writeText(fullValue);
          setIconLabel(copy, "duplicate", "Copiat");
          window.setTimeout(() => { setIconLabel(copy, "duplicate", "Copia"); }, 1200);
        });
        detail.append(copy);
      }
      row.append(term, detail);
      return row;
    }));
  }

  function tableHeader(labels) {
    const row = document.createElement("tr");
    labels.forEach((label) => {
      const cell = document.createElement("th");
      cell.textContent = label;
      row.append(cell);
    });
    const head = document.createElement("thead");
    head.append(row);
    return head;
  }

  function renderGrades(data) {
    const labels = {
      green: "Confiança alta",
      orange: "Confiança mitjana",
      red: "Confiança baixa",
      none: "Sense confiança",
    };
    const body = document.createElement("tbody");
    Object.entries(labels).forEach(([grade, text]) => {
      const row = document.createElement("tr");
      const label = document.createElement("td");
      const dot = document.createElement("i");
      dot.className = `grade-dot ${grade}`;
      label.append(dot, text);
      row.append(label);
      const matrix = data.decision_matrix[grade];
      [data.counts[grade], matrix.accepted, matrix.removed, matrix.pending].forEach((value) => {
        const cell = document.createElement("td");
        cell.textContent = number(value);
        row.append(cell);
      });
      body.append(row);
    });
    gradeTable.replaceChildren(
      tableHeader(["Confiança", "Total", "Acceptades", "Descartades", "Pendents"]),
      body,
    );
  }

  function renderProvenance(data) {
    const labels = {
      original: "Original del pipeline",
      edited: "Geometria editada",
      manual: "Creada manualment",
    };
    const body = document.createElement("tbody");
    Object.entries(labels).forEach(([origin, text]) => {
      const row = document.createElement("tr");
      const label = document.createElement("td");
      let icon;
      if (origin === "original") {
        icon = document.createElement("i");
        icon.className = "provenance-original";
      } else {
        icon = svgElement("svg", {
          class: `review-badge review-status-accepted review-origin-${origin}`,
          viewBox: "0 0 24 24",
          "aria-hidden": "true",
        });
        icon.append(svgElement("circle", { cx: 12, cy: 12, r: 10 }));
        icon.append(svgElement("path", {
          d: origin === "edited"
            ? "M8.4 14.2 14.6 8l2.4 2.4-6.2 6.2-3.2.8.8-3.2Z"
            : "M12 7v10M7 12h10",
        }));
      }
      label.append(icon, text);
      row.append(label);
      const matrix = data.decision_matrix[origin];
      [
        data.counts[origin],
        matrix.accepted,
        matrix.removed,
        matrix.pending,
        data.area_m2[origin] == null ? "—" : `${number(data.area_m2[origin], 1)} m²`,
      ].forEach((value) => {
        const cell = document.createElement("td");
        cell.textContent = String(value);
        row.append(cell);
      });
      body.append(row);
    });
    provenanceTable.replaceChildren(
      tableHeader(["Procedència", "Total", "Acceptades", "Descartades", "Pendents", "Àrea"]),
      body,
    );
  }

  function renderModels(performance) {
    const body = document.createElement("tbody");
    Object.entries(performance.models || {}).forEach(([name, data]) => {
      const row = document.createElement("tr");
      const countEntries = Object.entries(data)
        .filter(([key]) => key.endsWith("_count"))
        .map(([key, value]) => `${key.replaceAll("_", " ")}: ${value}`)
        .join(" · ");
      [
        name,
        data.status || "—",
        data.device || "—",
        data.time_s == null ? "—" : `${number(data.time_s, 1)} s`,
        countEntries || "—",
      ].forEach((value) => {
        const cell = document.createElement("td");
        cell.textContent = String(value);
        row.append(cell);
      });
      body.append(row);
    });
    modelTable.replaceChildren(
      tableHeader(["Model", "Estat", "Dispositiu", "Temps", "Resultats"]),
      body,
    );
  }

  function renderCustomDuration() {
    const estimate = analysisLogic.projectedDuration(
      activeDurationProjection,
      durationProjectionSeedCount.value,
    );
    durationProjectionCustomOutput.textContent = estimate == null
      ? "Introdueix un enter positiu"
      : analysisLogic.durationLabel(estimate);
  }

  function renderDurationProjection(projection) {
    activeDurationProjection = projection || null;
    const basis = projection && projection.basis ? projection.basis : {};
    durationProjectionPanel.hidden = false;
    durationProjectionStatus.classList.toggle("unsaved", !projection || !projection.available || basis.prepare_only !== false);
    if (!projection || !projection.available) {
      const reasons = {
        run_not_completed: "El resultat no declara una execució completada.",
        duration_unavailable: "El resultat no conté una durada positiva utilitzable.",
        seed_count_unavailable: "El resultat no conté un nombre positiu de llavors seleccionades.",
      };
      durationProjectionStatus.textContent = "No disponible";
      durationProjectionMethod.textContent = reasons[projection && projection.unavailable_reason]
        || "No hi ha prou metadades per calcular una projecció.";
      durationProjectionPresets.replaceChildren();
      durationProjectionSeedCount.disabled = true;
      durationProjectionCustomOutput.textContent = "Sense projecció";
      durationProjectionContext.textContent = "La interfície no completa ni infereix les metadades absents.";
      durationProjectionWarning.textContent = "";
      durationProjectionWarning.hidden = true;
      return;
    }

    durationProjectionStatus.textContent = basis.prepare_only === true
      ? "Només preparació"
      : basis.prepare_only === false ? "Pipeline complet" : "Abast no declarat";
    durationProjectionMethod.textContent = `Fórmula: T(n) = n × D / N, amb D = ${analysisLogic.durationLabel(basis.duration_s)} de temps real de paret i N = ${number(basis.selected_seed_count)} llavors. D ja inclou models, preparació, E/S, pauses i cache observades; no se sumen de nou.`;
    durationProjectionPresets.replaceChildren(...(projection.presets || []).map((preset) => {
      const card = document.createElement("article");
      card.className = "duration-projection-card";
      const label = document.createElement("span");
      label.textContent = `${number(preset.seed_count)} llavors`;
      const estimate = document.createElement("strong");
      estimate.textContent = analysisLogic.durationLabel(preset.estimated_duration_s);
      const note = document.createElement("small");
      note.textContent = "mateixa taxa observada";
      card.append(label, estimate, note);
      return card;
    }));
    durationProjectionSeedCount.disabled = false;
    renderCustomDuration();

    const context = [];
    if (basis.analysis_unit_count != null) {
      context.push(`${number(basis.selected_seed_count)} llavors es van processar com ${number(basis.analysis_unit_count)} unitats d’anàlisi`);
    }
    if (basis.parcel_source) {
      context.push(`parcel·les: ${String(basis.parcel_source).toUpperCase()}`);
    }
    if (basis.parcel_request_interval_s != null) {
      context.push(`pausa configurada: ${number(basis.parcel_request_interval_s, 2)} s per petició`);
    }
    const cache = basis.parcel_cache || {};
    if (Object.keys(cache).length) {
      context.push(`${number(cache.network_requests || 0)} peticions noves · ${number(cache.exact_cache_hits || 0)} hits exactes · ${number(cache.spatial_reuse_hits || 0)} reutilitzacions espacials · ${number(cache.validated_responses || 0)} respostes validades`);
    }
    durationProjectionContext.textContent = context.length
      ? `Condicions observades: ${context.join("; ")}.`
      : "El run no declara condicions parcel·làries addicionals.";
    const scopeWarning = basis.prepare_only === true
      ? " Aquesta taxa cobreix només la preparació, no una segmentació completa."
      : basis.prepare_only == null
        ? " El run no declara si inclou el pipeline complet o només la preparació."
        : "";
    durationProjectionWarning.hidden = false;
    durationProjectionWarning.textContent = `Estimació orientativa: assumeix la mateixa configuració, maquinari, imatgeria, xarxa, proporció d’agrupació i estat de cache.${scopeWarning}`;
  }

  const svgElement = (name, attributes = {}) => {
    const element = document.createElementNS("http://www.w3.org/2000/svg", name);
    Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, value));
    return element;
  };

  function renderBoxplot(distribution) {
    const card = document.createElement("article");
    card.className = "confidence-card";
    const header = document.createElement("header");
    const title = document.createElement("b");
    title.className = "field-heading-with-icon";
    title.append(iconElement("analysis"), document.createTextNode(distribution.model));
    const coverage = document.createElement("span");
    const total = distribution.coverage.with_score + distribution.coverage.without_score;
    coverage.textContent = `${distribution.coverage.with_score}/${total} màscares · ${distribution.metric.replaceAll("_", " ")} · ${distribution.source.replaceAll("_", " ")}`;
    header.append(title, coverage);
    const summaries = distribution.by_human_decision;
    const available = Object.values(summaries).filter(Boolean);
    const domainMax = Math.max(1, ...available.map((summary) => summary.max));
    const left = 105;
    const right = 610;
    const width = right - left;
    const scale = (value) => left + (Number(value) / domainMax) * width;
    const svg = svgElement("svg", {
      viewBox: "0 0 640 154",
      role: "img",
      "aria-label": `Distribució de ${distribution.metric} de ${distribution.model}`,
    });
    [0, 0.25, 0.5, 0.75, 1].forEach((fraction) => {
      const x = left + fraction * width;
      svg.append(svgElement("line", { x1: x, x2: x, y1: 18, y2: 128, class: "plot-grid" }));
      const label = svgElement("text", { x, y: 146, class: "plot-tick" });
      label.textContent = number(domainMax * fraction, 2);
      svg.append(label);
    });
    const labels = { accepted: "Acceptades", removed: "Descartades", pending: "Pendents" };
    Object.entries(labels).forEach(([key, label], index) => {
      const y = 35 + index * 42;
      const text = svgElement("text", { x: 0, y: y + 4, class: "plot-label" });
      text.textContent = label;
      svg.append(text);
      const summary = summaries[key];
      if (!summary) {
        const empty = svgElement("text", { x: left, y: y + 4, class: "plot-empty" });
        empty.textContent = "sense dades";
        svg.append(empty);
        return;
      }
      svg.append(svgElement("line", {
        x1: scale(summary.min), x2: scale(summary.max), y1: y, y2: y,
        class: `plot-whisker ${key}`,
      }));
      svg.append(svgElement("line", {
        x1: scale(summary.min), x2: scale(summary.min), y1: y - 6, y2: y + 6,
        class: `plot-whisker ${key}`,
      }));
      svg.append(svgElement("line", {
        x1: scale(summary.max), x2: scale(summary.max), y1: y - 6, y2: y + 6,
        class: `plot-whisker ${key}`,
      }));
      svg.append(svgElement("rect", {
        x: scale(summary.p25), y: y - 10,
        width: Math.max(2, scale(summary.p75) - scale(summary.p25)), height: 20,
        class: `plot-box ${key}`,
      }));
      svg.append(svgElement("line", {
        x1: scale(summary.median), x2: scale(summary.median), y1: y - 10, y2: y + 10,
        class: "plot-median",
      }));
      svg.append(svgElement("circle", {
        cx: scale(summary.mean), cy: y, r: 3, class: "plot-mean",
      }));
      const count = svgElement("text", {
        x: 635, y: y + 4, class: "plot-count", "text-anchor": "end",
      });
      count.textContent = `n=${summary.count}`;
      svg.append(count);
    });
    const aggregation = document.createElement("p");
    aggregation.className = "chart-note confidence-method";
    aggregation.textContent = distribution.aggregation;
    card.append(header, svg, aggregation);
    return card;
  }

  function renderConfidence(data) {
    const series = data.series || [];
    if (!series.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "Aquest paquet no conserva scores enllaçables amb les màscares revisables.";
      confidencePlots.replaceChildren(empty);
      return;
    }
    confidencePlots.replaceChildren(...series.map(renderBoxplot));
  }

  function renderInterpretation(data) {
    const reviewed = Number(data.summary.reviewed_percent || 0);
    interpretationNotice.hidden = false;
    interpretationNotice.className = `analysis-notice ${reviewed < 100 ? "warning" : "ok"}`;
    interpretationNotice.textContent = reviewed < 100
      ? `Només s’ha revisat el ${number(reviewed, 1)}% del resultat. Les distribucions són descriptives i encara no permeten concloure quin model funciona millor.`
      : "Revisió completa. Les diferències descriuen aquest cohort; no són precisió ni recall sense veritat terreny independent.";
  }

  function renderConsensus(consensus) {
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
      waiting_for_peer: "esperant un altre dictamen",
      awaiting_resolution: "esperant resolució",
      awaiting_adjudication: "per adjudicar",
      finalized_agreement: "acord",
      finalized_adjudication: "adjudicació",
    };
    const entries = Object.entries(states || {});
    if (!entries.length) return "—";
    return entries.map(([state, count]) => (
      `${labels[state] || state.replaceAll("_", " ")}: ${number(count)}`
    )).join(" · ");
  }

  function renderWorkflow(workflow) {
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
        `${number(workflow.item_states.waiting_for_peer || 0)} esperant un altre dictamen`,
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
    (workflow.collections || []).forEach((collection) => {
      const row = document.createElement("tr");
      [
        collection.name,
        collection.policy.replaceAll("_", " "),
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

  function comparisonCompatibility(current, baseline) {
    const issues = [];
    const currentExperiment = current.experiment || {};
    const baselineExperiment = baseline.experiment || {};
    if (!currentExperiment.source_sha256 || !baselineExperiment.source_sha256) {
      issues.push("falta el hash de la font");
    } else if (currentExperiment.source_sha256 !== baselineExperiment.source_sha256) {
      issues.push("la font de llavors és diferent");
    }
    if (
      !currentExperiment.source_selection_sha256
      || !baselineExperiment.source_selection_sha256
    ) {
      issues.push("falta l’empremta de la selecció de llavors");
    } else if (
      currentExperiment.source_selection_sha256
      !== baselineExperiment.source_selection_sha256
    ) {
      issues.push("la selecció de llavors no coincideix");
    }
    if (
      !currentExperiment.imagery_configuration_sha256
      || !baselineExperiment.imagery_configuration_sha256
    ) {
      issues.push("falta l’empremta de la imatgeria");
    } else if (
      currentExperiment.imagery_configuration_sha256
      !== baselineExperiment.imagery_configuration_sha256
    ) {
      issues.push("la imatgeria no coincideix");
    }
    return { compatible: issues.length === 0, issues };
  }

  function renderComparison(current, baseline) {
    if (!baseline) {
      comparisonPanel.hidden = true;
      comparisonTable.replaceChildren();
      return;
    }
    const compatibility = comparisonCompatibility(current, baseline);
    const complete = current.summary.reviewed_percent === 100
      && baseline.summary.reviewed_percent === 100;
    comparisonPanel.hidden = false;
    comparisonStatus.textContent = compatibility.compatible ? "Cohort compatible" : "No comparable";
    comparisonStatus.classList.toggle("unsaved", !compatibility.compatible);
    comparisonExplanation.textContent = compatibility.compatible
      ? complete
        ? "La font, la selecció i la imatgeria coincideixen. Els deltes de decisions descriuen els dos resultats completament revisats."
        : "La font, la selecció i la imatgeria coincideixen, però almenys un resultat té revisió incompleta; no es calculen deltes de decisions."
      : `Comparació informativa sense deltes: ${compatibility.issues.join("; ")}.`;
    const rows = [
      ["Màscares", "total", false],
      ["Revisió", "reviewed_percent", true],
      ["Acceptades", "accepted", true],
      ["Descartades", "removed", true],
      ["Pendents", "pending", true],
      ["Àrea activa (m²)", "active_area_m2", true],
    ];
    const body = document.createElement("tbody");
    rows.forEach(([label, key, reviewOutcome]) => {
      const row = document.createElement("tr");
      const baselineValue = baseline.summary[key];
      const currentValue = current.summary[key];
      const deltaAllowed = compatibility.compatible && (!reviewOutcome || complete);
      [
        label,
        number(baselineValue, key.includes("percent") || key.includes("area") ? 1 : 0),
        number(currentValue, key.includes("percent") || key.includes("area") ? 1 : 0),
        deltaAllowed && baselineValue != null && currentValue != null
          ? number(Number(currentValue) - Number(baselineValue), 1)
          : "—",
      ].forEach((value) => {
        const cell = document.createElement("td");
        cell.textContent = String(value);
        row.append(cell);
      });
      body.append(row);
    });
    comparisonTable.replaceChildren(
      tableHeader(["Mètrica", "Referència", "Seleccionat", "Delta"]),
      body,
    );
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
        "Àrea activa",
        number(summary.active_area_m2, 1),
        `m² · àrea coneguda en ${summary.area_known_count}/${summary.total}`,
      ),
    );
    renderInterpretation(data);
    renderConsensus(data.model_consensus);
    renderConfidence(data.confidence_distributions);
    renderProvenance(data.provenance);
    renderGrades(data.automatic_grades);
    renderModels(data.performance);
    renderDurationProjection(data.duration_projection);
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
    dataList(reasons, data.removal_reasons, "Encara no hi ha descarts");
  }

  function clearAnalysis(text) {
    metrics.replaceChildren();
    confidencePlots.replaceChildren();
    provenanceTable.replaceChildren();
    gradeTable.replaceChildren();
    modelTable.replaceChildren();
    renderConsensus(null);
    renderWorkflow(null);
    activeDurationProjection = null;
    durationProjectionPanel.hidden = true;
    [runData, experimentData, outputData, hardwareData, auditData, reasons].forEach((element) => (
      element.replaceChildren()
    ));
    interpretationNotice.hidden = true;
    comparisonPanel.hidden = true;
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
          { signal: loadController.signal },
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
      updateToolNavigation(projectKey, workspaceId);
      const url = new URL(window.location.href);
      url.searchParams.set("project", projectKey);
      url.searchParams.delete("workspace");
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

  function workspaceLabel(group, entry) {
    const parts = [group.label, entry.run_id || entry.label || "resultat"];
    if (entry.created_at) parts.push(String(entry.created_at).slice(0, 10));
    if (entry.models?.length) parts.push(entry.models.join(" + "));
    return parts.join(" · ");
  }

  function updateToolNavigation(projectKey, workspaceId = null) {
    const encodedProject = encodeURIComponent(projectKey);
    openExecution.href = projectKey.startsWith("external:")
      ? "/segment"
      : `/segment?project=${encodedProject}`;
    openReview.href = workspaceId
      ? `/review?project=${encodedProject}&workspace=${encodeURIComponent(workspaceId)}`
      : `/review?project=${encodedProject}`;
  }

  function populateComparisons(preferred = null) {
    const options = [{ value: "", label: "Sense comparació" }];
    groups.forEach((group) => {
      group.workspaces.forEach((entry) => options.push({
        value: entry.workspace_id,
        label: workspaceLabel(group, entry),
      }));
    });
    replaceOptions(compareWorkspaceSelect, options, preferred || "");
  }

  function selectProject(preferredWorkspace = null) {
    const group = groups.find((entry) => entry.key === projectSelect.value);
    const workspaces = group?.workspaces || [];
    activeWorkspace = workspaces.find(
      (entry) => entry.workspace_id === preferredWorkspace,
    ) || workspaces[0] || null;
    updateToolNavigation(projectSelect.value, activeWorkspace?.workspace_id);
    if (activeWorkspace) loadStatistics();
    else {
      clearAnalysis("Aquesta configuració encara no ha produït cap resultat revisable. Torna a Configuració per validar-la i executar-la.");
      const url = new URL(window.location.href);
      url.searchParams.set("project", projectSelect.value);
      url.searchParams.delete("workspace");
      window.history.replaceState(null, "", url);
    }
  }

  projectSelect.addEventListener("change", () => selectProject());
  compareWorkspaceSelect.addEventListener("change", loadStatistics);
  durationProjectionSeedCount.addEventListener("input", renderCustomDuration);

  request("/api/control/catalog").then((catalog) => {
    groups = catalog.projects.map((project) => ({
      key: project.slug,
      label: project.name || project.slug,
      workspaces: project.execution?.reviewable && project.execution?.workspace_id ? [{
        workspace_id: project.execution.workspace_id,
        label: project.name || project.slug,
        run_id: project.slug,
        created_at: project.execution.created_at,
        models: project.execution.models || [],
      }] : [],
    }));
    catalog.external_workspaces.forEach((workspace) => {
      groups.push({
        key: `external:${workspace.workspace_id}`,
        label: workspace.label || workspace.project_name || "Paquet extern",
        workspaces: [workspace],
      });
    });
    projectSelect.replaceChildren(...groups.map((group) => {
      const option = document.createElement("option");
      option.value = group.key;
      option.textContent = group.workspaces[0]
        ? workspaceLabel(group, group.workspaces[0])
        : `${group.label} · sense resultat`;
      return option;
    }));
    const query = new URLSearchParams(window.location.search);
    const requestedProject = query.get("project");
    const requestedWorkspace = query.get("workspace");
    const requestedComparison = query.get("compare");
    const selected = groups.find((group) => (
      group.key === requestedProject
      || group.workspaces.some((entry) => entry.workspace_id === requestedWorkspace)
    ));
    if (selected) projectSelect.value = selected.key;
    populateComparisons(requestedComparison);
    selectProject(requestedWorkspace);
  }).catch((error) => clearAnalysis(error.message));
})();
