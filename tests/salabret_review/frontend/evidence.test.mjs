import assert from 'node:assert/strict';
import test from 'node:test';
import {enrichReviewModelEvidence, reviewModelContributions} from '../../../salabret_review/static/model-evidence.mjs';
import {automaticReviewGrade, humanReviewStatus} from '../../../salabret_review/static/review-status.mjs';
import {evidenceForCapture} from '../../../salabret_review/static/review-scope.mjs';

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
