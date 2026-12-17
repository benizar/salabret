/** Keep editable rows in place while typing. The project payload remains an ordered list of names. */
export function projectTeamEditor(root, text, changed) {
  const body = root.querySelector('tbody'), template = root.querySelector('template');
  const add = root.querySelector('#team-add'), suggestions = root.querySelector('datalist');
  const inputs = () => [...body.querySelectorAll('input')];
  const draft = () => inputs().map(input => input.value);
  const other = root.querySelector('#project-other-people');
  let participants = [];

  function showParticipants() {
    const roster = new Set(draft().map(name => name.trim()));
    const names = participants.filter(name => !roster.has(name));
    other.textContent = names.length ? `${text.also}: ${names.join(' · ')}` : '';
    other.hidden = !names.length;
  }

  function validate() {
    const seen = new Set();
    for (const input of inputs()) {
      const name = input.value.trim();
      input.setCustomValidity(!name ? text.missing : seen.has(name) ? text.duplicate : '');
      seen.add(name);
    }
  }
  function updateRows() {
    for (const [i,row] of [...body.rows].entries()) {
      row.querySelector('label span').textContent = `${text.member} ${i+1}`;
      row.querySelector('button').setAttribute('aria-label',`${text.remove} ${i+1}`);
      row.querySelector('button').title = `${text.remove} ${i+1}`;
    }
    root.querySelector('#team-empty').hidden = body.rows.length > 0;
    validate(); showParticipants();
  }
  function append(value) {
    const row = template.content.firstElementChild.cloneNode(true), input = row.querySelector('input');
    input.value = value; body.append(row);
    return input;
  }
  add.onclick = () => { const input = append(''); updateRows(); changed(); input.focus(); };
  body.addEventListener('click', event => {
    const button = event.target.closest('button'); if (!button || button.disabled) return;
    const row = button.closest('tr');
    const next = (row.nextElementSibling || row.previousElementSibling)?.querySelector('input') || add;
    row.remove(); updateRows(); changed(); next.focus();
  });
  body.addEventListener('input',() => {validate(); showParticipants();});
  body.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing && event.target.matches('input')) {
      event.preventDefault();
      if (event.target.reportValidity()) (event.target.closest('tr').nextElementSibling?.querySelector('input') || add).focus();
    }
  });
  return {
    draft,
    load(values) { body.replaceChildren(); (values ?? []).forEach(append); updateRows(); },
    suggest(names, used=[]) {
      participants = used; showParticipants();
      const sorted = [...new Set(names)].sort((a,b) => a.localeCompare(b, document.documentElement.lang));
      suggestions.replaceChildren(...sorted.map(name => new Option(name,name)));
    },
  };
}
