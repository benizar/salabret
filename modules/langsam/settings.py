"""Configured paths, detector settings and prompt defaults for the standalone pipeline."""

from pathlib import Path
import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
MODULE_CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"

with CONFIG_PATH.open(encoding='utf-8') as stream:
    config = yaml.safe_load(stream)
module_config = {}
if MODULE_CONFIG_PATH.exists():
    with MODULE_CONFIG_PATH.open(encoding='utf-8') as stream:
        module_config = yaml.safe_load(stream)
config.update(module_config)

RAW_DIR = PROJECT_ROOT / config.get("output_path", "dist/masks") / "langsam"

DEFAULT_GRID = PROJECT_ROOT / "res" / "data" / "tiles" / "test_grid.geojson"
DEFAULT_ORTHO = PROJECT_ROOT / config.get("ortho_path", "sandbox/data/ortho")

# Geometric filters
MIN_POLYGON_AREA_M2 = float(config.get("min_polygon_area_m2", 1.0))
MAX_POLYGON_AREA_M2 = float(config.get("max_polygon_area_m2", 50000.0))
MERGE_DISTANCE_M = float(config.get("merge_distance_m", 5.0))
MAX_TILE_OCCUPANCY = float(config.get("max_tile_occupancy", 0.25))
MAX_ASPECT_RATIO = float(config.get("max_aspect_ratio", 8.0))

# Sub-tile configuration for GroundingDINO input
SUBTILE_SIZE_PX = int(config.get("subtile_size_px", 800))
SUBTILE_OVERLAP_PX = int(config.get("subtile_overlap_px", 128))

# NMS IoU threshold
NMS_IOU_THRESHOLD = float(config.get("nms_iou_threshold", 0.5))

# ---------------------------------------------------------------------------
# PV text prompts for GroundingDINO
# Each phrase must end with "." — GroundingDINO convention.
# Run one prompt at a time to avoid unwanted cross-associations.
# ---------------------------------------------------------------------------
PV_PROMPTS: list[str] = [
    "one solar panel.",
    "single solar panel.",
    "individual photovoltaic module.",
    "one rooftop solar panel.",
    "one solar cell.",
]
