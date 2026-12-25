import assert from 'node:assert/strict';
import test from 'node:test';
import {enrichReviewModelEvidence, reviewModelContributions} from '../../../salabret_review/static/model-evidence.mjs';
import {automaticReviewGrade, humanReviewStatus, humanReviewColors} from '../../../salabret_review/static/review-status.mjs';
import {evidenceForCapture} from '../../../salabret_review/static/review-scope.mjs';
import {captureDirections} from '../../../salabret_review/static/capture-orientation.mjs';

test('capture colors follow the visible decision including private votes and pending copies', () => {
  const color = data => humanReviewColors[humanReviewStatus(data)];
  const reviewed = {_review_state:'reviewed', _review_decision:'include', automatic_review_grade:'orange'};
  assert.equal(color(reviewed), '#23724a');
  assert.equal(color({...reviewed, _review_geometry_edited:true}), '#0072b2');
  assert.equal(color({...reviewed, _review_manually_created:true}), '#0072b2');
  assert.equal(color({...reviewed, _review_manually_created:true, _review_state:'pending'}), undefined);
  const vote = {...reviewed, _review_workflow_policy:'all_reviewers_independent'};
  assert.equal(color({...vote, _review_own_decision:'remove'}), '#A7352A');
  assert.equal(color({...vote, _review_own_decision:'uncertain'}), '#6F4B8B');
  assert.equal(color({...vote, _review_assignment_state:'assigned'}), undefined);
});

test('a legacy mask retains its generator; validator evidence does not become a human decision', () => {
  const item = {properties:{representative_mask_id:'m', source_mask_ids:['m'], source_detection_ids:['d'],
    automatic_consensus_grade:'green', validator_rejected_count:1, _review_state:'pending'}};
  enrichReviewModelEvidence(item, [
    ['masks', {features:[{properties:{mask_id:'m', proposal_model:'solarseg', segmenter:'solarseg_native'}}]}],
    ['detections', {features:[{properties:{detection_id:'v', model:'owlv2', appearance_validation_source_detection_id:'d', appearance_validation_accepted:false}}]}],
  ]);
  const rows = reviewModelContributions(item.properties);
  assert.equal(item.properties.representative_prompt_model, 'solarseg');
  assert.deepEqual(rows.find(r => r.model === 'solarseg').roles, ['representative_geometry','proposal']);
  assert.deepEqual(rows.find(r => r.model === 'owlv2').roles, ['validator']);
  assert.equal(automaticReviewGrade(item.properties), 'orange');
  assert.equal(humanReviewStatus(item.properties), 'pending');
});

test('capture scope uses recorded seeds and chips rather than adjacent features', () => {
  const feature = properties => ({properties});
  const own = evidenceForCapture(feature({
    source_fids:[44,45], source_sample_ids:['here'], source_chip_refs:['here:chip-a'],
    source_detection_ids:['d1'], source_mask_ids:['mask-a'],
  }), ['here']);
  assert(own('source_seeds', feature({source_fid:'44'})));
  assert(!own('source_seeds', feature({source_fid:'46'})));
  assert(own('origins', feature({sample_id:'here'})));
  assert(own('chip_bounds', feature({sample_id:'here', chip_id:'chip-a'})));
  assert(!own('chip_bounds', feature({sample_id:'here', chip_id:'chip-b'})));
  assert(!own('proposal_masks', feature({sample_id:'here', detection_id:'d2'})));
  assert(own('installations', feature({source_mask_ids:'mask-a,mask-b'})));
  assert(!own('roi_bounds', feature({sample_id:'elsewhere'})));
});

const origin = (lng, lat, properties) => ({
  geometry: {type: 'Point', coordinates: [lng, lat]}, properties,
});
const project = ([lat, lng]) => ({x: lng, y: -lat});

test('capture headings prefer seed lineage and choose the closest of its matches', () => {
  const heading = captureDirections([
    origin(0, 3, {source_seed_id: 'north', source_fid: 5, sample_id: 'one'}),
    origin(-5, 0, {source_seed_id: 'west', sample_id: 'two'}),
    origin(0, -1, {source_seed_id: 'unrelated', source_fid: 0, sample_id: 'one'}),
  ], project);
  assert.equal(heading({source_seed_ids: ['west', 'north'], source_fid: 0}, ['one', 'two'], [0, 0]), -90);
  assert.equal(heading({source_seed_id: 'west'}, ['one', 'two'], [0, 0]), 180);
  assert.equal(heading({source_fid: 0}, ['one'], [0, 0]), 90);
  assert.equal(heading({source_seed_id: 'missing'}, ['one'], [0, 0]), 0);
  assert.equal(heading({_review_manually_created: true, source_seed_id: 'west'}, [], [0, 0]), 0);
});

test('legacy headings use the recorded sample and follow the shorter path across the dateline', () => {
  const heading = captureDirections([
    origin(-178, 0, {sample_id: 'linked'}),
    origin(179, 1, {sample_id: 'elsewhere'}),
  ], project, 360);
  assert.equal(heading({}, ['linked'], [0, 179]), 0);
  assert.equal(heading({}, ['linked'], [0, -177]), 180);
  assert.equal(heading({}, ['linked'], [0, -178]), 0);
  assert.equal(heading({}, [], [0, -177]), 0);
});
