import {metadata} from './model-evidence.mjs';

const ids = value => (Array.isArray(value) ? value : String(value ?? '').split(','))
  .map(id => String(id).trim()).filter(Boolean);
export const lineageIds = (properties, fields) => fields.flatMap(field => ids(properties[field]));
const intersects = (known, candidates) => candidates.some(id => known.has(id));
const detectionLayers = new Set(['detections', 'proposal_masks']);
const masksAndInstallations = new Set(['masks', 'sample_installations', 'installations']);

/** Collect the recorded samples for a capture, including chip and retry lineage. */
export function sampleIdsFor(feature) {
  const properties = metadata(feature);
  const retry = properties.roi_retry;
  return [...new Set([
    ...(Array.isArray(properties.source_sample_ids) ? properties.source_sample_ids : []),
    ...(properties.sample_id ? [properties.sample_id] : []),
    ...(Array.isArray(properties.source_chip_refs)
      ? properties.source_chip_refs.map(value => String(value).split(':', 1)[0])
      : []),
    ...(Array.isArray(retry?.source_sample_ids) ? retry.source_sample_ids : []),
    ...(retry?.retry_sample_id ? [retry.retry_sample_id] : []),
  ].map(String))];
}

/** Match recorded lineage; a nearby seed is not necessarily a source of this mask. */
export function evidenceForCapture(item, sampleIds) {
  const mask = metadata(item);
  const samples = new Set(sampleIds);
  const fids = new Set(lineageIds(mask, ['source_fid', 'source_fids']));
  const seeds = new Set(lineageIds(mask, ['source_seed_id', 'source_seed_ids']));
  const chips = new Set([...ids(mask.source_chip_refs), ...ids(mask.roi_retry?.source_chip_refs)]);
  const detections = new Set(lineageIds(mask, ['detection_id', 'detection_ids', 'source_detection_ids', 'source_proposal_detection_ids']));
  const consensus = new Set(lineageIds(mask, ['consensus_id', 'consensus_ids']));
  const masks = new Set(lineageIds(mask, ['mask_id', 'mask_ids', 'source_mask_ids', '_review_item_id']));
  const parts = new Set(lineageIds(mask, ['part_id', 'part_ids', '_review_item_id']));
  const installations = new Set(lineageIds(mask, ['installation_id', 'installation_ids']));
  return (layer, feature) => {
    const row = metadata(feature);
    if (layer === 'roi_retry_seeds' || layer === 'roi_retry_fragments') {
      return Boolean(mask.roi_retry?.retry_id && mask.roi_retry.retry_id === row.retry_id);
    }
    if (layer === 'source_seeds') return intersects(fids, ids(row.source_fid));
    if (layer === 'chip_bounds' && chips.size && row.sample_id && row.chip_id) {
      return chips.has(`${row.sample_id}:${row.chip_id}`);
    }
    if (detectionLayers.has(layer) && detections.size && row.detection_id) {
      return detections.has(String(row.detection_id));
    }
    if (layer === 'consensus' && consensus.size && row.consensus_id) {
      return consensus.has(String(row.consensus_id));
    }
    if (masksAndInstallations.has(layer)) {
      const links = [
        [masks, lineageIds(row, ['mask_id', 'mask_ids', 'source_mask_ids'])],
        [parts, lineageIds(row, ['part_id', 'part_ids'])],
        [installations, ids(row.installation_id)],
        [consensus, lineageIds(row, ['consensus_id', 'consensus_ids'])],
      ].filter(([known, candidates]) => known.size && candidates.length);
      if (links.length) return links.some(([known, candidates]) => intersects(known, candidates));
    }
    if (layer === 'origins' && fids.size && row.source_fid != null) {
      return intersects(fids, ids(row.source_fid));
    }
    return intersects(samples, lineageIds(row, ['sample_id', 'source_sample_ids']))
      || intersects(seeds, lineageIds(row, ['source_seed_id', 'source_seed_ids']));
  };
}
