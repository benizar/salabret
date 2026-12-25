export const DISTRIBUTED_REVIEW = 'distributed_independent';
export const ALL_REVIEW = 'all_reviewers_independent';
export const GENEROUS_REVIEW = 'generous';
const CROSSED_REVIEW = 'double_independent_adjudication';

export const assignedReview = policy => policy === DISTRIBUTED_REVIEW || policy === GENEROUS_REVIEW;

const strategies = {
  [DISTRIBUTED_REVIEW]: {
    label: 'Individual repartida',
    description: 'Cada persona rep un lot. Cada captura té una persona responsable.',
  },
  [CROSSED_REVIEW]: {
    label: 'Creuada',
    description: 'Tria tres persones: dues revisen cada captura per separat i la tercera resol el desacord.',
  },
  [ALL_REVIEW]: {
    label: 'Independent de tot l’equip',
    description: 'Cada persona revisa totes les captures per separat. El resultat es resol per majoria.',
  },
  [GENEROUS_REVIEW]: {
    label: 'A estall',
    description: 'Tothom revisa la mateixa cua. Les captures es reserven per lots per evitar repetir feina.',
  },
};

/** Let an operator configure the strategy and roster before the first review. */
export function reviewStrategyPicker(configure) {
  const section = document.getElementById('review-strategy');
  section.innerHTML = `<summary>Estratègia de revisió</summary>
    <p id="review-strategy-current"></p>
    <form id="review-strategy-form" hidden>
      <label for="review-strategy-select">Repartiment</label>
      <select id="review-strategy-select" aria-describedby="review-strategy-description"></select>
      <p id="review-strategy-description"></p>
      <label id="review-strategy-size-field" hidden>Captures per lot
        <input id="review-strategy-size" type="number" min="1" max="250" step="1" value="10" required>
      </label>
      <fieldset><legend>Participants</legend><div id="review-strategy-roster"></div></fieldset>
      <div class="dialog-actions"><button type="submit" id="review-strategy-start" disabled>Inicia la ronda</button></div>
    </form>`;
  const form = document.getElementById('review-strategy-form');
  const select = document.getElementById('review-strategy-select');
  const roster = document.getElementById('review-strategy-roster');
  const description = document.getElementById('review-strategy-description');
  const current = document.getElementById('review-strategy-current');
  const start = document.getElementById('review-strategy-start');
  const size = document.getElementById('review-strategy-size');
  const selectedIds = () => [...roster.querySelectorAll('input:checked')].map(input => input.value);
  let pending = false;
  select.replaceChildren(...Object.entries(strategies).map(
    ([value, strategy]) => new Option(strategy.label, value),
  ));

  function sync() {
    const count = selectedIds().length;
    const generous = select.value === GENEROUS_REVIEW;
    document.getElementById('review-strategy-size-field').hidden = !generous;
    size.disabled = !generous;
    description.textContent = strategies[select.value].description;
    start.disabled = pending || !size.validity.valid || (select.value === CROSSED_REVIEW ? count !== 3 : count === 0);
  }

  form.addEventListener('change', sync);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (start.disabled) return;
    pending = true;
    sync();
    try {
      await configure(select.value, selectedIds(), size.disabled ? undefined : size.valueAsNumber);
    } finally {
      pending = false;
      sync();
    }
  });

  return {
    section,
    update(summary) {
      section.hidden = !summary;
      if (!summary) return;
      current.textContent = summary.configured
        ? strategies[summary.policy]?.label || summary.policy
        : 'Revisió local. Afig les persones que hi participaran i tria com repartir-la.';
      if (summary.policy === GENEROUS_REVIEW) current.textContent += ` · ${summary.batch_size} per lot · ${summary.unclaimed} per demanar`;
      form.hidden = summary.configured;
      const selected = new Set(selectedIds());
      roster.replaceChildren(...summary.reviewers.map(({reviewer_id, display_name, role_label}) => {
        const label = document.createElement('label');
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = reviewer_id;
        input.checked = selected.has(reviewer_id);
        label.append(input, role_label ? `${display_name} · ${role_label}` : display_name);
        return label;
      }));
      sync();
    },
  };
}
