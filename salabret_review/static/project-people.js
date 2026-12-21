/** Keep editable rows in place while typing. The project payload remains an ordered list of names. */
function projectTeamEditor(root, text) {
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
  add.onclick = () => { const input = append(''); updateRows(); input.focus(); };
  body.addEventListener('click', event => {
    const button = event.target.closest('button'); if (!button || button.disabled) return;
    const row = button.closest('tr');
    const next = (row.nextElementSibling || row.previousElementSibling)?.querySelector('input') || add;
    row.remove(); updateRows(); next.focus();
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

/** Edit the saved roster and select the active name independently of the project form. */
export function mountProjectPeople(button, pane, projectSlug, text, actions) {
  const form = pane.querySelector('#people-form');
  const sessionForm = pane.querySelector('#session-form');
  const sessionSummary = pane.querySelector('#session-summary');
  const message = pane.querySelector('#team-message');
  const save = pane.querySelector('#team-save');
  const session = window.SalabretSession;
  const editor = projectTeamEditor(form, text);
  let version = 0;
  let previous = [];

  function refreshAccess() {
    const slug = projectSlug();
    button.hidden = !slug;
    if (actions.isActive(pane) && pane.dataset.project !== slug) actions.close(false);
  }

  function renderSession() {
    const current = session.current?.slug === pane.dataset.project ? session.current : null;
    const actor = current?.actor && current.actor !== 'Furtiu' ? current.actor : 'Furtiu (anònim)';
    sessionSummary.textContent = `Operador: ${actor}${current ? ` · sessió ${current.id.slice(0, 8)}` : ''}`;
    sessionForm.elements.alias.value = current && current.actor !== 'Furtiu' ? current.actor : '';
  }

  async function request(url, options) {
    const response = await fetch(url, options);
    const body = await response.json();
    if (!response.ok) throw Error(body.detail || response.statusText);
    return body;
  }

  const url = slug => `/api/control/projects/${encodeURIComponent(slug)}/people`;
  button.onclick = async () => {
    const slug = projectSlug();
    if (!slug) return;
    if (actions.isActive(pane) && !actions.root.hidden) {
      actions.close();
      return;
    }
    pane.dataset.project = slug;
    editor.load([]);
    editor.suggest([]);
    form.inert = true;
    message.textContent = 'Carregant les persones…';
    actions.open(pane, button, {onClose: () => { ++version; }});
    const ticket = ++version;
    renderSession();
    try {
      const {team} = await request(url(slug));
      if (ticket !== version) return;
      previous = team;
      editor.load(team);
      editor.suggest(['Furtiu', ...team]);
      form.inert = false;
      message.textContent = '';
      window.SalabretFlow.people(slug).then(({names, participants}) => {
        if (ticket === version) editor.suggest(['Furtiu', ...names], participants);
      }).catch(() => {});
    } catch (error) {
      if (ticket === version) message.textContent = error.message;
    }
  };
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    const slug = pane.dataset.project, ticket = version;
    const team = editor.draft().map(name => name.trim());
    form.inert = true;
    save.disabled = true;
    try {
      const headers = await session.headers(slug);
      const result = await request(url(slug), {method: 'PUT',
        headers: {...headers, 'Content-Type': 'application/json'}, body: JSON.stringify({team, previous})});
      window.dispatchEvent(new Event('salabret:people-changed'));
      if (ticket === version) {
        previous = result.team;
        editor.load(previous);
        window.SalabretFlow.people(slug).then(({names, participants}) => {
          if (ticket === version) editor.suggest(['Furtiu', ...names], participants);
        }).catch(() => {});
        message.textContent = 'Llista de persones desada.';
      }
    } catch (error) {
      if (ticket === version) message.textContent = error.message;
    } finally {
      save.disabled = false;
      if (ticket === version) form.inert = false;
    }
  };
  async function chooseActor(fresh) {
    if (sessionForm.inert) return;
    const slug = pane.dataset.project, ticket = version;
    sessionForm.inert = true;
    try {
      if (fresh) await session.enter(slug, {fresh: true});
      else await session.identify(slug, sessionForm.elements.alias.value);
    } catch (error) {
      if (ticket === version) sessionSummary.textContent = error.message;
    } finally {
      sessionForm.inert = false;
      if (ticket === version) sessionForm.elements.alias.focus();
    }
  }
  sessionForm.onsubmit = event => { event.preventDefault(); chooseActor(false); };
  pane.querySelector('#new-session').onclick = () => chooseActor(true);
  window.addEventListener('salabret:project-changed', refreshAccess);
  document.addEventListener('project-session-changed', renderSession);
  refreshAccess();
}
