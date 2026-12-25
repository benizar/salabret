import {GENEROUS_REVIEW, reviewStrategyPicker} from '/static/review-strategy.mjs';
import {workspaceActions} from '/static/workspace-actions.js';

/** Configure the review workspace of any completed eixida from Campanyes. */
export function campaignReview(request) {
  const el = id => document.getElementById(id);
  const panel = el('campaign-review-action'), open = el('open-review-plan');
  const runs = el('campaign-review-run'), collections = el('campaign-review-collection');
  const people = el('campaign-review-people'), message = el('campaign-review-message');
  const map = el('campaign-review-map'), roster = el('campaign-review-roster');
  let project, options = [], revision = 0, summary, profiles = [];
  const api = path => `/api/workspaces/${encodeURIComponent(runs.value)}${path}`;
  const workflow = () => api(`/collections/${encodeURIComponent(collections.value)}/workflow`);
  const strategy = reviewStrategyPicker(async (policy, reviewer_ids, batch_size) => {
    const ticket = revision;
    try {
      const saved = await request(workflow(), {method: 'POST', body: JSON.stringify({policy, reviewer_ids, batch_size})});
      if (ticket !== revision) return;
      showPlan(saved);
      message.textContent = 'Pla de revisió desat.';
    } catch (error) {
      if (ticket === revision) message.textContent = error.message;
    }
  });

  function showPlan(plan) {
    summary = plan;
    strategy.update(plan);
    people.hidden = !plan || (plan.configured && plan.policy !== GENEROUS_REVIEW);
    const participants = plan?.configured ? plan.reviewers : [];
    const named = Boolean(plan?.available_members);
    el('campaign-review-name').hidden = people.elements.name.disabled = named;
    el('campaign-review-profile').hidden = people.elements.member.disabled = !named;
    if (named) {
      const current = new Set(participants.map(person => person.reviewer_id));
      const available = plan.available_members.filter(person => !current.has(person.reviewer_id));
      people.hidden = people.hidden || !plan.configured || !available.length;
      people.elements.member.replaceChildren(...available.map(person =>
        new Option(`${person.display_name} · ${person.role_label}`, person.reviewer_id)));
    }
    roster.hidden = !participants.length;
    roster.replaceChildren(...participants.map(person => {
      const entry = document.createElement('li');
      const profile = plan.available_members?.find(entry => entry.reviewer_id === person.reviewer_id);
      entry.textContent = profile ? `${profile.display_name} · ${profile.role_label}` : person.display_name;
      return entry;
    }));
  }

  async function load(selectRun = false) {
    const ticket = ++revision;
    message.textContent = '';
    map.hidden = true;
    showPlan(null);
    try {
      if (selectRun) {
        const values = runs.value ? await request(api('/collections')) : [];
        if (ticket !== revision) return;
        collections.replaceChildren(...values.filter(entry => entry.purpose === 'mask_output')
          .map(entry => new Option(entry.name, entry.collection_id)));
      }
      if (!collections.value) {
        message.textContent = 'Encara no hi ha cap eixida amb captures per revisar.';
        return;
      }
      const [planSummary, reviewers] = await Promise.all([request(workflow()), request(api('/reviewers'))]);
      if (ticket !== revision) return;
      profiles = reviewers;
      const plan = options.find(entry => entry.execution.workspace_id === runs.value);
      map.href = `/review?${new URLSearchParams({project: project.slug, calada: plan.calada_id})}`;
      map.hidden = false;
      showPlan(planSummary);
      strategy.section.open = true;
    } catch (error) {
      if (ticket === revision) message.textContent = error.message;
    }
  }

  runs.onchange = () => load(true);
  collections.onchange = () => load();
  people.onsubmit = async event => {
    event.preventDefault();
    const display_name = people.elements.name.value.trim();
    const ticket = revision;
    const profile = summary?.available_members?.find(person => person.reviewer_id === people.elements.member.value);
    if (summary?.available_members ? !profile : !display_name) return;
    try {
      const existing = profiles.find(person => person.display_name === display_name);
      const workflowUrl = workflow();
      const reviewer = profile || existing || await request(api('/reviewers'), {
        method: 'POST', body: JSON.stringify({display_name, enroll: false}),
      });
      if (ticket !== revision) return;
      if (summary?.policy === GENEROUS_REVIEW) {
        await request(`${workflowUrl}/participants`, {
          method: 'POST', body: JSON.stringify({reviewer_id: reviewer.reviewer_id}),
        });
      }
      if (ticket !== revision) return;
      people.reset();
      await load();
    } catch (error) {
      if (ticket === revision) message.textContent = error.message;
    }
  };
  open.onclick = () => {
    const actions = workspaceActions();
    actions.root.append(panel);
    actions.open(panel, open);
    load(true);
  };
  return (owner, selected) => {
    const next = (owner?.calades || []).filter(
      plan => plan.execution?.workspace_id && plan.execution.reviewable && !plan.execution.stale,
    );
    const previous = project?.slug === owner?.slug ? runs.value : '';
    project = owner;
    open.disabled = !owner;
    el('campaign-review-names').replaceChildren(...(owner?.team || []).map(name => new Option(name)));
    if (JSON.stringify(next.map(plan => plan.execution.workspace_id))
        === JSON.stringify(options.map(plan => plan.execution.workspace_id))) return;
    options = next;
    runs.replaceChildren(...options.map(plan => new Option(plan.calada_name, plan.execution.workspace_id)));
    runs.value = options.find(plan => plan.execution.workspace_id === previous || plan.calada_id === selected)
      ?.execution.workspace_id || runs.options[0]?.value || '';
    if (!panel.hidden) load(true);
  };
}
