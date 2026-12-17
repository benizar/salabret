/** Describe the selected file and layer, independently of its source downloads. */
export function vectorSourceSummary(meta, size, labels, lang) {
  const parts = [];
  if (meta.municipality) parts.push(`${labels.pilot}: ${meta.municipality}`);
  if (meta.province_codes) parts.push(`${labels.provinces}: ${meta.province_codes}`);
  if (meta.id) parts.push(meta.id);
  if (Number.isSafeInteger(meta.file_bytes)) parts.push(`${labels.file}: ${size(meta.file_bytes)}`);
  if (Number.isSafeInteger(meta.feature_count)) {
    parts.push(`${meta.feature_count.toLocaleString(lang)} ${meta.feature_count === 1 ? labels.record : labels.records}`);
  }
  return parts;
}
