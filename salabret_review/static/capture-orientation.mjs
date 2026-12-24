import {lineageIds} from './review-scope.mjs';

function addToIndex(index, id, origin) {
  if (id === undefined) return;
  if (!index.has(id)) index.set(id, []);
  index.get(id).push(origin);
}

const lookup = (index, ids) => [...ids].flatMap(id => index.get(id) ?? []);
const compatible = (ids, id) => !ids.size || id === undefined || ids.has(id);

/** Project the eixida's origins once so marker headings do not depend on the viewport. */
export function captureDirections(origins, project, worldWidth) {
  const bySeed = new Map();
  const byFid = new Map();
  const bySample = new Map();
  for (const {geometry, properties = {}} of origins) {
    if (geometry?.type !== 'Point') continue;
    const [lng, lat] = geometry.coordinates;
    if (!Number.isFinite(lat) || !Number.isFinite(lng)) continue;
    const seed = lineageIds(properties, ['source_seed_id'])[0];
    const fid = lineageIds(properties, ['source_fid'])[0];
    const sample = lineageIds(properties, ['sample_id'])[0];
    const origin = {point: project([lat, lng]), seed, fid};
    addToIndex(bySeed, seed, origin);
    addToIndex(byFid, fid, origin);
    addToIndex(bySample, sample, origin);
  }

  return (properties, samples, latLng) => {
    if (properties._review_manually_created === true) return 0;
    const seeds = new Set(lineageIds(properties, ['source_seed_id', 'source_seed_ids']));
    const fids = new Set(lineageIds(properties, ['source_fid', 'source_fids']));
    let candidates = lookup(bySeed, seeds);
    if (!candidates.length) {
      candidates = lookup(byFid, fids).filter(origin => compatible(seeds, origin.seed));
    }
    if (!candidates.length) {
      candidates = lookup(bySample, samples).filter(origin => (
        compatible(seeds, origin.seed) && compatible(fids, origin.fid)
      ));
    }
    if (!candidates.length) return 0;

    const center = project(latLng);
    let heading = 0;
    let shortest = Infinity;
    for (const {point} of candidates) {
      let dx = point.x - center.x;
      if (worldWidth && Math.abs(dx) > worldWidth / 2) dx -= Math.sign(dx) * worldWidth;
      const dy = point.y - center.y;
      const distance = dx * dx + dy * dy;
      if (distance < shortest) {
        shortest = distance;
        heading = distance ? Math.atan2(dy, dx) * 180 / Math.PI : 0;
      }
    }
    return heading;
  };
}
