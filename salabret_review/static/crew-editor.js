/** Edit the same campaign profiles at creation and later from Persones. */
export function crewEditor(container, changed = () => {}) {
  const rows = document.createElement('div');
  const add = document.createElement('button');
  add.type = 'button';
  add.textContent = 'Afig una persona';
  const note = document.createElement('p');
  note.className = 'action-hint';
  container.replaceChildren(note, rows, add);
  let published = false;

  function append(member = {}, creatorId) {
    const row = document.createElement('div');
    row.className = 'crew-member';
    row.innerHTML = `<label>Nom<input class="crew-name" required maxlength="120" autocomplete="off"></label>
      <label>Rol<select class="crew-role"><option value="patron">Patró</option><option value="fisher">Pescador</option></select></label>`;
    const role = row.querySelector('select');
    const name = row.querySelector('input');
    name.value = member.name || '';
    role.value = member.role || (rows.childElementCount ? 'fisher' : 'patron');
    role.onchange = () => {
      if (role.value === 'patron') {
        for (const other of rows.querySelectorAll('select')) if (other !== role) other.value = 'fisher';
      }
    };
    if (member.reviewer_id) {
      row.dataset.id = member.reviewer_id;
      const active = document.createElement('label');
      active.className = 'crew-active';
      active.innerHTML = '<input type="checkbox"> Actiu';
      active.querySelector('input').checked = member.active;
      row.append(active);
      if (member.reviewer_id === creatorId) name.parentElement.firstChild.textContent = 'Nom · creador';
    } else {
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = 'Lleva';
      remove.onclick = () => {
        row.remove();
        changed();
        add.focus();
      };
      row.append(remove);
    }
    if (published) {
      const login = document.createElement('label');
      login.className = 'crew-login';
      login.innerHTML = 'Compte de Tailscale<input maxlength="254" autocomplete="off" spellcheck="false" placeholder="Sense accés remot">';
      login.querySelector('input').value = member.login || '';
      row.append(login);
    }
    rows.append(row);
    return name;
  }
  add.onclick = () => { append().focus(); changed(); };
  function draft() {
    return [...rows.children].map(row => ({
      reviewer_id: row.dataset.id,
      name: row.querySelector('.crew-name').value.trim(),
      role: row.querySelector('select').value,
      active: row.querySelector('[type=checkbox]')?.checked ?? true,
      login: row.querySelector('.crew-login input')?.value.trim(),
    }));
  }
  return {
    draft,
    load(data = {}) {
      rows.replaceChildren();
      published = Boolean(data.published);
      note.textContent = data.creator_id
        ? 'El Patró coordina la campanya en local i pot revisar. Els Pescadors només poden revisar.'
        : 'Tria com a Patró qui crea la campanya. Les altres persones seran Pescadors.';
      note.textContent += published
        ? ' Deixa el compte buit per retirar l’accés remot. Desactivar un perfil conserva el seu historial.'
        : ' Els perfils es guarden amb la campanya. L’accés remot es configura a banda.';
      const members = data.members?.length ? data.members : [{}];
      members.forEach((member, index) => append(
        !data.creator_id && !index && !members.some(p => p.role === 'patron')
          ? {...member, role: 'patron'} : member,
        data.creator_id,
      ));
    },
    value() {
      const members = draft();
      const patrons = members.filter(person => person.role === 'patron');
      if (patrons.length !== 1 || !patrons[0].active) throw Error('Tria un únic Patró actiu.');
      if (members.some(person => !person.name)) throw Error('Completa els noms de l’equip.');
      const names = members.map(person => person.name.toLocaleLowerCase().replace(/\s+/g, ' '));
      if (new Set(names).size !== names.length) throw Error('Cada persona necessita un nom diferent.');
      return members;
    },
  };
}
