/** URL for a bounded viewport of an approved local raster. */
export function rasterPreviewUrl(source, crs, bounds, width, height) {
  const scale = Math.min(1, 1024 / Math.max(width, height));
  const query = new URLSearchParams({
    value: source.value, project: source.project || '', crs, bbox: bounds.join(','),
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  });
  return `/api/control/spatial/raster-preview?${query}`;
}
