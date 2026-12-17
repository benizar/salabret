export function rasterMetadata({dataset, raster, pantena}) {
  return {...pantena, file_bytes:dataset.file_bytes, source_file_bytes:raster.source_file_bytes,
    bands:raster.bands, width:raster.width, height:raster.height, dependencies:raster.dependencies};
}

export function vectorMetadata(payload, layer) {
  return {...payload.pantena, file_bytes:payload.dataset.file_bytes, feature_count:layer.feature_count,
    geometry:layer.geometry, crs:layer.crs};
}
