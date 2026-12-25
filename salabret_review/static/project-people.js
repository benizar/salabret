import {crewEditor} from './crew-editor.js';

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
  const roles = form.querySelector('#assign-roles'), panel = form.querySelector('#crew-roles');
  const members = crewEditor(panel);
  const published = form.querySelector('#published-review');
  let version = 0;
  let previous;

  function showRoles() {
    panel.hidden = !roles.checked;
    for (const control of panel.querySelectorAll('input, select, button')) control.disabled = !roles.checked;
    for (const control of form.querySelectorAll('#project-team input')) control.disabled = roles.checked;
    form.querySelector('#project-team').hidden = form.querySelector('#team-add').hidden = roles.checked;
    form.querySelector('#team-empty').hidden = roles.checked || Boolean(editor.draft().length);
    save.textContent = roles.checked ? 'Desa els perfils' : 'Desa la llista';
  }
  roles.onchange = () => {
    if (roles.checked) members.load({members: editor.draft().map(name => ({name}))});
    showRoles();
  };
  function load(data) {
    previous = data.previous;
    roles.checked = form.querySelector('#define-crew').hidden = Boolean(data.creator_id || data.published);
    sessionForm.hidden = Boolean(data.creator_id);
    published.hidden = !data.origin;
    if (data.origin) published.querySelector('a').href = data.origin;
    editor.load(previous.team);
    members.load(data);
    showRoles();
  }

  function refreshAccess() {
    const slug = projectSlug();
    button.hidden = !slug;
    if (actions.isActive(pane) && pane.dataset.project !== slug) actions.close(false);
  }

  function renderSession() {
    const current = session.current?.slug === pane.dataset.project ? session.current : null;
    const actor = current?.actor && current.actor !== 'Furtiu' ? current.actor : 'Furtiu (anònim)';
    sessionSummary.textContent = current?.member ? `${current.member.role_label}: ${current.member.name}`
      : `Operador: ${actor}${current ? ` · sessió ${current.id.slice(0, 8)}` : ''}`;
    sessionForm.elements.alias.value = current && current.actor !== 'Furtiu' ? current.actor : '';
  }

  async function request(url, options) {
    const response = await fetch(url, options);
    const body = await response.json();
    if (!response.ok) throw Error(body.detail || response.statusText);
    return body;
  }

  const url = (slug, endpoint = 'crew') => `/api/control/projects/${encodeURIComponent(slug)}/${endpoint}`;
  button.onclick = async () => {
    const slug = projectSlug();
    if (!slug) return;
    if (actions.isActive(pane) && !actions.root.hidden) {
      actions.close();
      return;
    }
    pane.dataset.project = slug;
    panel.hidden = published.hidden = true;
    sessionForm.hidden = true;
    editor.load([]);
    editor.suggest([]);
    form.inert = true;
    message.textContent = 'Carregant les persones…';
    actions.open(pane, button, {onClose: () => { ++version; }});
    const ticket = ++version;
    renderSession();
    try {
      const data = await request(url(slug), {headers: await session.headers(slug)});
      if (ticket !== version) return;
      load(data);
      editor.suggest(['Furtiu', ...previous.team]);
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
    form.inert = true;
    save.disabled = true;
    try {
      const withRoles = roles.checked;
      const payload = withRoles ? {previous, members: members.value()}
        : {team: editor.draft().map(name => name.trim()), previous: previous.team};
      if (withRoles && (!session.current?.member ||
          payload.members.find(person => person.role === 'patron').reviewer_id !== session.current.member.reviewer_id)
          && !window.dispatchEvent(new Event('salabret:before-patron-change', {cancelable: true}))) {
        throw Error('Acaba de desar o cancel·la l’edició abans de canviar el Patró.');
      }
      const headers = await session.headers(slug);
      const result = await request(url(slug, withRoles ? 'crew' : 'people'), {method: 'PUT',
        headers: {...headers, 'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
      if (withRoles && session.current?.slug === slug) {
        const patron = result.members.find(person => person.role === 'patron');
        if (session.current.member?.reviewer_id !== patron.reviewer_id || session.current.member?.name !== patron.name) {
          await session.enter(slug, {fresh:true});
        }
      }
      window.dispatchEvent(new Event('salabret:people-changed'));
      if (ticket === version) {
        if (withRoles) load(result);
        else {
          previous.team = result.team;
          editor.load(result.team);
        }
        window.SalabretFlow.people(slug).then(({names, participants}) => {
          if (ticket === version) editor.suggest(['Furtiu', ...names], participants);
        }).catch(() => {});
        message.textContent = withRoles ? 'Perfils desats.' : 'Llista de persones desada.';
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
