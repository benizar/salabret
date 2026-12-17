import assert from 'node:assert/strict';
import test from 'node:test';
import {parseExtent, formatExtent, zoomAt} from '../../../salabret_web/static/panels/bbox.mjs';
import {devicePresentation} from '../../../salabret_web/static/panels/device.mjs';
import {eligibilityPresenter} from '../../../salabret_web/static/panels/eligibility.mjs';
import {vectorSourceSummary} from '../../../salabret_web/static/panels/vector-source.mjs';
import {selectionLabel} from '../../../salabret_web/static/panels/project-library.mjs';

test('library describes each plan separately from the input layer total', () => {
  const text = {all:'Tota la capa',filtered:'Totes les elegibles',upTo:'Fins a',region:'Regió',random:'Aleatòria',randomSeed:'llavor'};
  assert.equal(selectionLabel({selection:{count:null}},text),'Tota la capa');
  assert.equal(selectionLabel({selection:{count:null,filters:{municipality:'Vila-seca'}}},text),'Totes les elegibles · municipality = Vila-seca');
  assert.equal(selectionLabel({selection:{count:5,strategy:'random',random_seed:32}},text),'Fins a 5 · Aleatòria · llavor 32');
  assert.match(selectionLabel({selection:{source_fids:[3,2],region:{crs:'EPSG:25831',bbox:[1,2,3,4]}}},text),/2 FID: 3, 2 · Regió EPSG:25831/);
});

test('vector source cards distinguish a pilot file from the original download', () => {
  const labels = {file:'Fitxer',pilot:'Extracte',provinces:'Província',record:'registre',records:'registres'};
  const values = {municipality:'Vila-seca',file_bytes:425984,feature_count:425,payload_bytes:236327311};
  assert.deepEqual(vectorSourceSummary(values,n=>`${n} B`,labels,'ca'),
    ['Extracte: Vila-seca','Fitxer: 425984 B','425 registres']);
  const provincial = {province_codes:'43',file_bytes:621060096,payload_bytes:236327311};
  assert.deepEqual(vectorSourceSummary(provincial,n=>`${n} B`,labels,'ca'),['Província: 43','Fitxer: 621060096 B']);
});

test('pasted extents round-trip without axis swaps or inferred units', () => {
  const region = {crs:'EPSG:4326',bbox:[1,-41,2,43]};
  assert.deepEqual(parseExtent(formatExtent(region),'EPSG:25831'),region);
  assert.deepEqual(parseExtent('srs=CRS:84&bbox=1,-41,2,43',''),region);
  assert.deepEqual(parseExtent('350000, 4550000, 350100, 4550050','EPSG:25831').bbox,[350000,4550000,350100,4550050]);
  for (const bad of ['1,,2,3','3,1,1,2','1,2,Infinity,4','bbox=1,2,3,4&CRS=EPSG:4326','-90,100,10,101']) {
    assert.throws(() => parseExtent(bad,'EPSG:4326'));
  }
});

test('wheel zoom keeps the location under the cursor fixed', () => {
  const next = zoomAt([0,0,100,50],[75,10],.5);
  assert.deepEqual(next,[37.5,5,87.5,30]);
  assert.deepEqual(zoomAt(next,[75,10],2),[0,0,100,50]);
});

test('a CPU server never silently changes a saved CUDA request', () => {
  assert.equal(devicePresentation('auto',false,false).choose,false);
  assert.equal(devicePresentation('cuda',false,false).adapt,true);
  assert.equal(devicePresentation('cuda',false,true).adapt,false);
  assert.equal(devicePresentation('auto',true,false).choose,true);
  assert.equal(devicePresentation('auto',null,false).status,'unknown');
});

test('a late source count cannot replace the count recorded in a closed plan', async () => {
  let release, started;
  const pending = new Promise(resolve => {started=resolve;});
  const count = eligibilityPresenter(() => {started(); return new Promise(resolve => {release=resolve;});},
    () => assert.fail('superseded query was rendered'), {recordedMany:'registrades'}, 'ca');
  count.update('/sample',{}); await pending;
  count.update('/saved',{}, {recorded:0});
  release({count:200}); await Promise.resolve();
  assert.deepEqual(count.current,{count:0,message:'0 registrades'});
});
