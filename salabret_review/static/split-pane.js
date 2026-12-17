// Widths are UI preferences, independent of the project and its dirty state.
export function splitter({panel, label, side, limits, preferred, apply, key}) {
  const bar = document.createElement('div');
  bar.className = 'pane-splitter'; bar.tabIndex = 0;
  for (const [k,v] of Object.entries({role:'separator','aria-orientation':'vertical',
    'aria-controls':panel.id,'aria-label':label,title:label})) bar.setAttribute(k,v);
  let width, wanted, drag;
  try { const n = Number(localStorage.getItem(key)); if (Number.isFinite(n) && n > 0) wanted = n; } catch {}
  function layout() {
    const [min,max] = limits(); width = Math.round(Math.max(min, Math.min(max, wanted ?? preferred())));
    apply(width);
    for (const [k,v] of Object.entries({min,max,now:width})) bar.setAttribute(`aria-value${k}`,String(Math.round(v)));
    bar.setAttribute('aria-valuetext', `${width} px`);
  }
  function resize(value) {
    wanted = value; layout(); wanted = width;
  }
  function persist() { try { localStorage.setItem(key,String(width)); } catch {} }
  bar.onpointerdown = e => {
    if (e.button !== 0 || drag) return;
    e.preventDefault(); bar.focus({preventScroll:true});
    drag = {id:e.pointerId,x:e.clientX,width}; bar.setPointerCapture(e.pointerId);
  };
  bar.onpointermove = e => { if (drag?.id === e.pointerId) resize(drag.width + side*(e.clientX-drag.x)); };
  bar.onlostpointercapture = () => { if (drag) persist(); drag = null; };
  bar.onkeydown = e => {
    const [min,max] = limits();
    const next = {Home:min,End:max,ArrowLeft:width-side*16,ArrowRight:width+side*16}[e.key];
    if (next !== undefined) { e.preventDefault(); resize(next); persist(); }
  };
  bar.ondblclick = () => { wanted = undefined; layout(); try { localStorage.removeItem(key); } catch {} };
  return {bar,layout};
}
