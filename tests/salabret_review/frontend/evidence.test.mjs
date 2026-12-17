import assert from 'node:assert/strict';
import test from 'node:test';
import {enrichReviewModelEvidence, reviewModelContributions} from '../../../salabret_review/static/model-evidence.mjs';
import {automaticReviewGrade, humanReviewStatus} from '../../../salabret_review/static/review-status.mjs';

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
