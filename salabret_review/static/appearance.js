// Paint saved appearance before the first frame; system mode stays live via CSS.
(() => {
  const key = 'salabret:appearance';
  const valid = value => ['light','dark'].includes(value) ? value : 'system';
  const read = () => { try { return valid(localStorage.getItem(key)); } catch { return 'system'; } };
  const root = document.documentElement, system = matchMedia('(prefers-color-scheme: dark)');
  const update = () => {
    const preferred = root.dataset.appearance;
    root.dataset.uiScheme = preferred === 'dark' || preferred === 'light' ? preferred
      : root.dataset.desktopScheme || (system.matches ? 'dark' : 'light');
  };
  const apply = value => { root.dataset.appearance = valid(value); update(); };
  apply(read());
  system.addEventListener('change', update);
  new MutationObserver(update).observe(root, {attributes:true,attributeFilter:['data-desktop-scheme']});
  window.addEventListener('storage', e => { if (!e.key || e.key === key) apply(read()); });
  window.salabretAppearance = value => {
    apply(value); try { localStorage.setItem(key,valid(value)); } catch {}
  };
})();
