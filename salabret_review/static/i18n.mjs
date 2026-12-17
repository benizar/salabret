/** Load a bundled UI catalogue by document language, falling back to Catalan. */
export async function loadMessages(directory, language = document.documentElement.lang) {
  const primary = language.toLowerCase().split('-')[0];
  for (const locale of new Set([/^[a-z]{2,3}$/.test(primary) ? primary : 'ca','ca'])) {
    const response = await fetch(new URL(`${locale}.json`,directory));
    if (response.ok) return response.json();
  }
  throw Error('No s’han pogut carregar els textos de la interfície.');
}
