import {byId, iconElement, setIconLabel} from './dom.js';

/** Progress, logs and final run sheets. The controller supplies current state and job operations. */
export function executionResult({state:getRunState, modelLabel, executionLabel, readLog, cancelJob}) {
  const segmentLogic = window.SalabretSegmentLogic;
  let expandedLogJobId = null;
  const ui = {
    executionPanel: byId("execution-panel"),
    executionState: byId("execution-state"),
    executionSummary: byId("execution-summary"),
    executionModels: byId("execution-models"),
    executionActions: byId("execution-actions"),
    jobLog: byId("job-log"),
  };
  function fact(label, value, note = "", iconName = null) {
    const element = document.createElement("div");
    element.className = "project-fact";
    const title = document.createElement("span");
    if (iconName) {
      title.className = "field-heading-with-icon";
      title.append(iconElement(iconName), document.createTextNode(label));
    } else {
      title.textContent = label;
    }
    const content = document.createElement("b");
    content.textContent = value ?? "—";
    element.append(title, content);
    if (note) {
      const detail = document.createElement("small");
      detail.textContent = note;
      element.append(detail);
    }
    return element;
  }

  function elapsed(job) {
    const start = new Date(job.started_at || job.created_at).getTime();
    const end = job.finished_at ? new Date(job.finished_at).getTime() : Date.now();
    const seconds = Math.max(0, Math.floor((end - start) / 1000));
    return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  }

  function timestamp(value) {
    if (!value) return null;
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime())
      ? String(value)
      : parsed.toLocaleString("ca-ES", { dateStyle: "short", timeStyle: "medium" });
  }

  function duration(value) {
    if (value == null || !Number.isFinite(Number(value))) return null;
    const seconds = Number(value);
    if (seconds < 60) return `${seconds.toLocaleString("ca-ES", { maximumFractionDigits: 2 })} s`;
    const minutes = Math.floor(seconds / 60);
    const remainder = Math.round(seconds % 60);
    return `${minutes} min ${remainder} s`;
  }

  const runtimeLabels = {
    status: "Estat",
    device: "Dispositiu real",
    time_s: "Temps",
    reason: "Motiu",
    candidate_policy: "Política",
    model_name: "Model",
    raw_count: "Resultats bruts",
    detection_count: "Deteccions",
    proposal_count: "Propostes",
    group_count: "Grups",
    accepted_group_count: "Grups acceptats",
    accepted_proposal_count: "Propostes acceptades",
    consensus_count: "Consensos",
    native_mask_count: "Màscares natives",
    sam2_mask_count: "Màscares del segmentador",
    invalid_prompt_count: "Prompts no vàlids",
    mask_count: "Màscares",
    box_like_mask_count: "Màscares rectangulars",
    installation_candidate_count: "Instal·lacions candidates",
    deduplicated_mask_count: "Màscares deduplicades",
    global_installation_count: "Instal·lacions globals",
  };
  const runtimeStateLabels = {
    ok: "Correcte",
    skipped: "Omès",
    partial: "Parcial",
    failed: "Fallit",
  };

  function modelResultCard(name, metadata, { segmenter = false } = {}) {
    const card = document.createElement("article");
    card.className = `model-result-card${segmenter ? " segmenter" : ""}`;
    const header = document.createElement("header");
    const title = document.createElement("h3");
    title.textContent = segmenter
      ? `Generació de màscares · ${metadata.model_name || "màscares natives / SAM2"}`
      : modelLabel(name);
    title.className = "heading-with-icon";
    const titleText = document.createElement("span");
    titleText.textContent = title.textContent;
    title.replaceChildren(iconElement("models"), titleText);
    const state = document.createElement("span");
    state.className = `job-state ${metadata.status || "configured"}`;
    state.textContent = runtimeStateLabels[metadata.status]
      || metadata.status
      || "Sense resultat";
    header.append(title, state);
    const details = document.createElement("dl");
    Object.entries(metadata).forEach(([key, value]) => {
      if (key === "status" || value == null || value === "") return;
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = runtimeLabels[key] || key.replaceAll("_", " ");
      detail.textContent = key === "time_s" ? duration(value) : String(value);
      row.append(term, detail);
      details.append(row);
    });
    card.append(header, details);
    return card;
  }

  function renderExecutionModels(execution) {
    if (!execution) {
      ui.executionModels.replaceChildren();
      return;
    }
    const modelNames = [...new Set([
      ...(execution.models || []),
      ...Object.keys(execution.model_results || {}),
    ])];
    const cards = modelNames.map((name) => modelResultCard(
      name,
      execution.model_results?.[name] || {},
    ));
    if (Object.keys(execution.segmenter || {}).length) {
      cards.push(modelResultCard("segmenter", execution.segmenter, { segmenter: true }));
    }
    ui.executionModels.replaceChildren(...cards);
  }

  function renderExecution() {
    const {project, job, active, creating} = getRunState();
    const execution = project?.execution;
    ui.executionPanel.hidden = !project || creating || (!job && !execution);
    byId('job-progress').hidden = !active;
    if (ui.executionPanel.hidden) return;
    const frozen = segmentLogic.isReadOnlyExecution(execution);
    const state = active?.state || execution?.state || job?.state || "configured";
    ui.executionState.className = `job-state ${state}`;
    ui.executionState.textContent = ({queued:'En cua', running:'En curs', failed:'Ha fallat', cancelled:'Cancel·lada', succeeded:'Acabada'})[state] || executionLabel(project);
    if (active) {
      const bar = byId('stage-progress');
      const measured = Number.isInteger(active.completed) && active.total > 0;
      if (measured) { bar.max = active.total; bar.value = active.completed; }
      else bar.removeAttribute('value');
      byId('stage-label').textContent = `${active.message || 'Iniciant el procés'}${measured ? ` · ${active.completed} de ${active.total} fases acabades` : ''}`;
    }
    byId('inspect-frozen').hidden = !frozen;
    byId('run-title').textContent = frozen ? 'Calada immutable' : 'Estat de la calada';
    const cards = [];
    if (active) {
      cards.push(
        fact("Estat", active.message || active.stage, elapsed(active)),
        fact("Dispositiu", active.device, '', 'device'),
        fact('Executada per', (active.operators || []).join(', ') || 'No registrat'),
      );
    } else if (frozen) {
      const failures = Object.entries(execution.model_results || {}).filter(([,v]) => v.status === 'failed');
      if (failures.length) ui.executionState.textContent = 'Inferència incompleta';
      else if (execution.prepare_only) ui.executionState.textContent = 'Només preparació';
      cards.push(fact('Configuració', execution.stale ? 'Diferent de la registrada' : 'Només lectura', 'Tria «Nova calada» per provar altres paràmetres.'),
        ...failures.map(([name,v]) => {
          const errors = (v.errors || []).join(' · ');
          const label = modelLabel(name);
          const reason = /permission denied|permís denegat/i.test(errors) ? 'Permís denegat: comprova l’accés als fitxers i a la memòria cau dels pesos.' : errors || 'Consulta el registre del procés.';
          return fact(label, 'No ha pogut completar la inferència', reason);
        }));
    } else if (execution) {
      cards.push(fact('Resultat', executionLabel(project), 'Valida la configuració abans de tornar a executar-la.'));
    }
    if (job?.error) cards.push(fact("Error", job.error));
    ui.executionSummary.replaceChildren(...cards);
    ui.executionActions.replaceChildren();
    ui.jobLog.hidden = expandedLogJobId !== job?.job_id;
    if (job) {
      const log = document.createElement("button");
      log.className = "button";
      log.type = "button";
      const expanded = expandedLogJobId === job.job_id;
      const toggle = segmentLogic.logToggleState(expanded);
      setIconLabel(log, "log", toggle.label);
      log.setAttribute("aria-controls", "job-log");
      log.setAttribute("aria-expanded", String(toggle.expanded));
      log.addEventListener("click", async () => {
        if (expandedLogJobId === job.job_id) {
          expandedLogJobId = null;
          renderExecution();
          return;
        }
        const payload = await readLog(job.job_id);
        ui.jobLog.textContent = payload.log || "El procés encara no ha escrit cap línia al registre d’execució.";
        expandedLogJobId = job.job_id;
        renderExecution();
      });
      ui.executionActions.append(log);
    }
    if (active) {
      const cancel = document.createElement("button");
      cancel.className = "button danger";
      cancel.type = "button";
      setIconLabel(cancel, "close", "Cancel·la l’execució");
      cancel.addEventListener("click", async () => {
        await cancelJob(active.job_id);
      });
      ui.executionActions.append(cancel);
    }
  }

  byId('inspect-frozen').onclick = () => {
    const {execution: run} = getRunState().project;
    const modal = byId('frozen-dialog');
    const entries = [['Mode', run.prepare_only ? 'Només preparació · sense inferència' : 'Preparació i inferència'],
      ['Ortofoto', [run.imagery?.provider, run.imagery?.product, run.imagery?.year].filter(Boolean).join(' · ')],
       ['Llavors seleccionades', run.selection?.selected_seed_count], ['Executada per', run.operators?.join(', ')],
       ...(run.selection?.region ? [['Regió del pla', `${run.selection.region.crs} [${run.selection.region.bbox.join(', ')}]`]] : []),
      ['Galeria de control', run.gallery?.index ? `${run.gallery.cases} fitxes · ${run.gallery.index}` : run.gallery?.max_cases === 0 ? 'Desactivada' : null],
      ['Dispositiu', run.device], ['Final', timestamp(run.completed_at)], ['Durada', duration(run.duration_s)]];
    modal.querySelector('dl').replaceChildren(...entries.map(([key,value]) => {
      const row = document.createElement('div'), term = document.createElement('dt'), data = document.createElement('dd');
      term.textContent = key; data.textContent = value === 0 ? '0' : value || 'No registrat'; row.append(term,data); return row;
    }));
    renderExecutionModels(run.prepare_only ? null : run);
    modal.showModal();
  };

  return renderExecution;
}
