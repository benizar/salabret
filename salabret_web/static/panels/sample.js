import {eligibilityPresenter} from './eligibility.mjs';

/** Present the plan's selection independently of model settings and save operations. */
export function samplePresenter({form,dialog,summary,region,source,request,reveal,text}) {
  const f = form.elements, byId = id => document.getElementById(id);
  const counter = eligibilityPresenter(request,render,text);
  const fids = () => f.source_fids.value.split(',').map(s=>s.trim()).filter(Boolean);
  function filters() {
    const value = JSON.parse(f.source_filters.value || '{}');
    if (!value || Array.isArray(value) || typeof value !== 'object') throw Error(text.invalidFilters);
    return value;
  }
  function render() {
    const {count,message} = counter.current;
    byId('eligible-seed-count').textContent = message;
    f.selection_mode.options[0].textContent = count == null ? text.filtered
      : `${text.filtered} (${count.toLocaleString(document.documentElement.lang)})`;
    const mode = f.selection_mode.value;
    let title = `${text.all} · ${message || text.pending}`, method = text.order;
    if (mode === 'count') {
      title = `${text.upTo} ${f.count.value || '?'} ${Number(f.count.value) === 1 ? text.seedOne : text.seedMany}`;
      method = f.selection_strategy.selectedOptions[0].textContent;
      if (f.selection_strategy.value === 'random') method += ` · ${text.random} ${f.random_seed.value || 0}`;
    } else if (mode === 'fids') {
      const ids = fids(); title = ids.length ? `${ids.length} FID` : text.noFids; method = ids.join(', ');
    }
    let area = text.layer, filterLabel = text.noFilters;
    try { const r = region.value(); if (r) area = `${text.region} ${r.crs} [${r.bbox.join(', ')}]`; }
    catch { area = text.invalidRegion; }
    try { const n = Object.keys(filters()).length; if (n) filterLabel = `${n} ${n===1 ? text.filterOne : text.filterMany}`; }
    catch { filterLabel = text.invalidFilters; }
    const label = document.createElement('span'), name = document.createElement('b'), detail = document.createElement('small');
    label.textContent = text.selected; name.textContent = title; detail.textContent = [area,method,filterLabel].filter(Boolean).join(' · ');
    summary.replaceChildren(label,name,detail);
  }
  function update(retry=false) {
    const context = source();
    if (context && (f.selection_mode.value === 'all' || dialog.open)) {
      try { counter.update(context.url,{region:region.value(),source_filters:filters()},{revisionKey:context.hash,retry,recorded:context.recorded}); }
      catch { counter.update('',null,{invalid:text.invalid}); }
    } else counter.update('',null);
    render();
  }
  function fields() {
    const counted = f.selection_mode.value === 'count', random = counted && f.selection_strategy.value === 'random';
    for (const [selector,show] of [['.count-field,.strategy-field',counted],['.fids-field',f.selection_mode.value === 'fids'],['.stratify-field,.random-field',random]]) {
      dialog.querySelectorAll(selector).forEach(el => {el.hidden = !show;});
    }
    update();
  }
  function payload() {
    const counted = f.selection_mode.value === 'count', strategy = counted ? f.selection_strategy.value : 'source_order';
    let checkedRegion, checkedFilters;
    try { checkedRegion = region.value(); }
    catch (error) { reveal(f.region_extent); byId('seed-selection-message').textContent = error.message; throw error; }
    try { checkedFilters = filters(); }
    catch { reveal(f.source_filters); byId('seed-selection-message').textContent = text.invalidFilters; throw Error(text.invalidFilters); }
    return {region:checkedRegion, source_filters:checkedFilters, selection_mode:f.selection_mode.value,
      count:f.count.value,source_fids:fids(), selection_strategy:strategy,random_seed:counted ? f.random_seed.value : 0,
      stratify_by:strategy === 'random' ? f.stratify_by.value : ''};
  }
  return {update,fields,payload};
}
