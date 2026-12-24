export const DISTRIBUTED_REVIEW = 'distributed_independent';
export const ALL_REVIEW = 'all_reviewers_independent';
const CROSSED_REVIEW = 'double_independent_adjudication';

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
};

/** Let an operator configure the strategy and roster before the first review. */
export function reviewStrategyPicker(configure) {
  const section = document.getElementById('review-strategy');
  const form = document.getElementById('review-strategy-form');
  const select = document.getElementById('review-strategy-select');
  const roster = document.getElementById('review-strategy-roster');
  const description = document.getElementById('review-strategy-description');
  const current = document.getElementById('review-strategy-current');
  const start = document.getElementById('review-strategy-start');
  const selectedIds = () => [...roster.querySelectorAll('input:checked')].map(input => input.value);
  let pending = false;
  select.replaceChildren(...Object.entries(strategies).map(
    ([value, strategy]) => new Option(strategy.label, value),
  ));

  function sync() {
    const count = selectedIds().length;
    description.textContent = strategies[select.value].description;
    start.disabled = pending || (select.value === CROSSED_REVIEW ? count !== 3 : count === 0);
  }

  form.addEventListener('change', sync);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (start.disabled) return;
    pending = true;
    sync();
    try {
      await configure(select.value, selectedIds());
    } finally {
      pending = false;
      sync();
    }
  });

  return {
    update(summary) {
      section.hidden = !summary;
      if (!summary) return;
      current.textContent = summary.configured
        ? strategies[summary.policy]?.label || summary.policy
        : 'Revisió local. Afig les persones que hi participaran i tria com repartir-la.';
      form.hidden = summary.configured;
      const selected = new Set(selectedIds());
      roster.replaceChildren(...summary.reviewers.map(({reviewer_id, display_name}) => {
        const label = document.createElement('label');
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = reviewer_id;
        input.checked = selected.has(reviewer_id);
        label.append(input, display_name);
        return label;
      }));
      sync();
    },
  };
}
