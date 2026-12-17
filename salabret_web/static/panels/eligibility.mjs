// Keep only the current read-only query. Late responses may never relabel another draft.
export function eligibilityPresenter(request, changed, text, lang=document.documentElement.lang) {
  let key, revision = 0, timer, controller;
  let state = {count:null, message:''};
  function update(url, payload, {revisionKey='', invalid='', retry=false, recorded=null}={}) {
    const next = JSON.stringify([url,payload,revisionKey,invalid,recorded]);
    if (key === next && !retry) return state;
    key = next; const ticket = ++revision;
    clearTimeout(timer); controller?.abort();
    if (Number.isSafeInteger(recorded) && recorded >= 0) {
      state = {count:recorded,message:`${recorded.toLocaleString(lang)} ${recorded === 1 ? text.recordedOne : text.recordedMany}`};
      return state;
    }
    state = {count:null, message:invalid || (url ? text.counting : '')};
    if (!url || invalid) return state;
    controller = new AbortController(); const {signal} = controller;
    timer = setTimeout(async () => {
      try {
        const {count} = await request(url, {method:'POST',body:JSON.stringify(payload),signal});
        if (ticket !== revision) return;
        if (!Number.isSafeInteger(count) || count < 0) throw Error(text.badResponse);
        state = {count, message:`${count.toLocaleString(lang)} ${count === 1 ? text.eligibleOne : text.eligibleMany}`};
      } catch (error) {
        if (ticket !== revision) return;
        state = {count:null, message:`${text.unavailable}: ${error.message}`};
      }
      changed();
    },250);
    return state;
  }
  return {update, get current(){return state;}};
}
