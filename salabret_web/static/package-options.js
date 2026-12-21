// Both ways of opening a project snapshot show the same, live disk budget.
window.packageOptions = (host, project, changed) => {
  const label = document.createElement('label'), select = document.createElement('select');
  label.className = 'field'; label.append('Tipus de còpia', select);
  select.add(new Option('Referències · disc de dades i empremtes', 'reference'));
  select.add(new Option('Vinculada · inclou els vectors i retalls', 'linked'));
  select.add(new Option('De zona · peces dels plans desats', 'area'));
  select.add(new Option('Completa · inclou tots els fitxers font', 'full'));
  const note = document.createElement('p'), report = document.createElement('output');
  report.className = 'package-budget'; report.setAttribute('role','status'); host.append(label,note,report);
  let serial = 0, ready = '', controller;
  const current = () => `${project()}\n${select.value}`;
  function bytes(n) {
    let i = 0; const units = ['B','KiB','MiB','GiB','TiB'];
    while (n >= 1024 && i < units.length-1) { n /= 1024; i++; }
    return `${n.toLocaleString('ca',{maximumFractionDigits:1})} ${units[i]}`;
  }
  async function estimate() {
    const ticket = ++serial, key = current(); ready = ''; changed();
    controller?.abort(); controller = new AbortController();
    note.textContent = select.value === 'reference'
      ? 'Conserva plans, sessions, resultats i empremtes. Els vectors i el VRT externs es resolen al disc original. Els retalls amb empremta de píxels es tornen a verificar en exportar i importar i no es dupliquen.'
      : select.value === 'linked'
      ? 'Inclou els vectors complets i els resultats. El mosaic extern queda vinculat: per continuar treballant amb tota la cobertura cal el disc original o una rèplica verificada.'
      : select.value === 'area' ? 'Per treballar sense el disc original: conserva les peces senceres que cobreixen les seleccions de les eixides i proves desades. Fora d’aquestes peces cal l’original. Inclou els pesos disponibles.'
      : 'Inclou totes les peces del mosaic i les memòries cau. El ZIP64 admet fitxers grans, però la compressió no garanteix que un mosaic ja comprimit ocupe menys.';
    report.textContent = 'Calculant el volum sense copiar dades…';
    try {
      const response = await fetch(`/api/control/projects/${encodeURIComponent(project())}/package-estimate?mode=${select.value}`,{signal:controller.signal});
      const data = await response.json(); if (!response.ok) throw Error(data.detail || response.statusText);
      if (ticket !== serial || key !== current()) return;
      const c = data.categories;
      const lines = [`A incloure (abans de comprimir): ${bytes(data.estimated_bytes)} · ${data.file_count} fitxers`,
        `Configuració, vectors i altres: ${bytes(c.project)} · Resultats: ${bytes(c.results)} · Imatgeria inclosa: ${bytes(c.imagery)} · Memòries cau incloses: ${bytes(c.run_cache+c.shared_caches)}`];
      if (data.linked_vrts) lines.push(`Ortofoto externa que no es copia: ${bytes(data.linked_bytes)} · ${data.linked_vrts} VRT`);
      if (data.linked_vectors) lines.push(`Vectors externs referenciats amb SHA-256: ${data.linked_vectors} · ${bytes(data.linked_vector_bytes)}`);
      if (data.omitted_raster_bytes) lines.push(`Retalls i xips regenerables que no es copien: ${bytes(data.omitted_raster_bytes)}`);
      for (const s of data.area_sources) lines.push(`Peces de zona: ${s.tiles} de ${s.source_tiles} · ${bytes(s.tile_bytes)}`);
      lines.push(`Espai lliure: ${bytes(data.free_bytes)} · Límit del paquet: ${bytes(data.limit_bytes)}`);
      if (data.fits) ready = key;
      if (data.estimated_bytes > data.limit_bytes) lines.push('Supera el límit abans de comprimir.' + (select.value === 'reference' ? '' : ' Amb accés a les fonts originals, prova la còpia de referències.'));
      if (data.estimated_bytes > data.free_bytes) lines.push('No hi ha prou espai lliure a la destinació.');
      report.textContent = lines.join('\n'); changed();
    } catch (e) { if (ticket === serial) { report.textContent = e.message; changed(); } }
  }
  select.onchange = estimate;
  return {estimate, mode:() => select.value, ready:() => ready === current(), reset:() => { ready = ''; ++serial; controller?.abort(); select.value = 'reference'; changed(); }};
};
