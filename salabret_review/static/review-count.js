// Keep the navigation count independent of map filters and individual assignments.
(() => {
  let selected, last = 0, seq = 0;
  window.showReviewCount = async (id, force = false) => {
    const link = document.querySelector('.tool-navigation a[data-stage="review"], .tool-navigation a[href^="/review"]');
    if (!link || (selected === id && !force && Date.now() - last < 15000)) return;
    let badge = link.querySelector('.review-count');
    if (!badge) { badge = document.createElement('span'); badge.className = 'review-count'; link.append(badge); }
    if (selected !== id) badge.textContent = '';
    selected = id; last = Date.now(); const ticket = ++seq;
    if (!id) return;
    try {
      const response = await fetch(`/api/control/workspaces/${encodeURIComponent(id)}/pending`);
      if (!response.ok) throw Error();
      const {pending} = await response.json();
      if (ticket === seq && Number.isInteger(pending)) {
        badge.textContent = ` (${pending})`; badge.title = `${pending} màscares pendents de revisió final`;
      }
    } catch { if (ticket === seq) badge.textContent = ''; }
  };
})();
