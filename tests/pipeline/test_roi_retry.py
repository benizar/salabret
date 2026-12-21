"""Verify the automatic ROI retry with georeferenced crops and scripted model output."""

from pathlib import Path
from typing import Any, Callable

import fiona
import numpy as np
import pytest
import rasterio
import yaml
from PIL import Image
from rasterio.shutil import copy as copy_raster
from rasterio.transform import from_origin
from shapely.geometry import Point, box, mapping

from salabret_pipeline.detectors.pixels import RawDetection
from salabret_pipeline.imagery.receipts import recorded_cache_files, verify_inputs
from salabret_pipeline.project import RunSpec, initialize_project
from salabret_pipeline.project_test import run_project
from salabret_pipeline.roi_retry import plan_roi_retries
from salabret_pipeline.types import Chip, PreparedSample, Seed, Segmentation
from salabret_review import GeoPackageReviewRepository


def test_roi_retry_completes_only_matching_fragments_in_the_same_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run the same CPU pipeline twice on scripted native masks, keeping failed fragments."""
    project = initialize_project("roi-retry", projects_root=tmp_path)
    seed_path = project.root / "data/seeds/seeds.gpkg"
    seed_path.parent.mkdir(parents=True, exist_ok=True)
    x, y = 350000, 4550000
    with fiona.open(
        seed_path, "w", driver="GPKG", layer="seeds", crs="EPSG:25831",
        schema={"geometry": "Point", "properties": {}},
    ) as seeds:
        seeds.write({"geometry": mapping(Point(x, y)), "properties": {}})
    tile = tmp_path / "ortho.tif"
    with rasterio.open(
        tile, "w", driver="GTiff", width=128, height=128, count=3, dtype="uint8",
        crs="EPSG:25831", transform=from_origin(x - 64, y + 64, 1, 1),
    ) as raster:
        raster.write(np.full((3, 128, 128), 100, dtype=np.uint8))
    vrt = tmp_path / "ortho.vrt"
    copy_raster(tile, vrt, driver="VRT")
    project = project.with_overrides({"pipeline": {
        "imagery": {
            "context_size_m": 48, "resolution_m": 1,
            "sources": [{
                "name": "project-imagery", "type": "geotiff_collection",
                "folders": [str(vrt)], "catalog_path": "sandbox/cache/catalog.sqlite",
            }],
        },
        "crop_profiles": {"solarseg": {"size_m": 32, "overlap_m": 16}},
    }})
    calls: list[int] = []

    def scripted_runner(
        model: str, _config: dict[str, Any], device: str, _cache: Path,
    ) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
        assert model == "solarseg" and device == "cpu"
        pass_index = len(calls)
        calls.append(0)

        def detect(image: Image.Image) -> list[RawDetection]:
            chip_index = calls[pass_index]
            calls[pass_index] += 1
            assert image.size == (32, 32)
            boxes = {
                (0, 0): [
                    (0, 10, 5, 14),  # outer left, recovered by the second pass
                    (2, 0, 6, 4),    # outer top, kept when the second pass finds nothing
                    (27, 16, 32, 20),  # internal chip edge only
                ],
                (1, 0): [(11, 14, 19, 18), (20, 2, 24, 6)],  # matching and unrelated
                (1, 1): [(20, 2, 24, 6)],  # unrelated
            }.get((pass_index, chip_index), [])
            results = []
            for left, top, right, bottom in boxes:
                mask = np.zeros((32, 32), dtype=bool)
                mask[top:bottom, left:right] = True
                results.append(RawDetection((left, top, right, bottom), 0.9, "test", mask))
            return results

        return detect, lambda: None

    monkeypatch.setattr("salabret_pipeline.models._runner_for", scripted_runner)
    stages = []

    def progress(stage: str, _step: int, _total: int, _message: str) -> None:
        stages.append(stage)

    result = run_project(
        project, RunSpec(run_id="roi-test", model_names=("solarseg",), device="cpu", visual_limit=0),
        progress=progress,
    )
    assert calls == [4, 2]
    assert stages.index("segmentation") < stages.index("roi-retry") < stages.index("outputs")
    with result["manifest_path"].open() as stream:
        metadata = yaml.safe_load(stream)
    retries = metadata["roi_retry"]
    recovered, kept = retries["attempts"]
    assert retries["recovered"] == 1
    assert recovered["status"] == "recovered" and recovered["fragment_coverage"] == 1.0
    assert kept["status"] == "no_replacement"
    assert metadata["outputs"]["counts"]["source_seeds"] == 1
    assert verify_inputs(project)["windows"] == 3
    assert len(recorded_cache_files([project])) == 9  # one original ROI, four chips, two retry pairs

    workspace = result["geopackage_path"]
    with fiona.open(workspace, layer="roi_retry_seeds") as seeds:
        assert len(seeds) == 2 and all(seed.geometry.type == "Point" for seed in seeds)
    with fiona.open(workspace, layer="roi_retry_fragments") as fragments:
        assert {feature.properties["mask_id"] for feature in fragments} == {
            *recovered["source_mask_ids"], *kept["source_mask_ids"],
        }
    masks = GeoPackageReviewRepository(workspace).list_items("masks")
    assert len(masks) == 3
    assert any(item.geometry.equals(box(x - 27, y + 10, x - 19, y + 14)) for item in masks)
    assert {item.properties["roi_retry"]["status"] for item in masks if "roi_retry" in item.properties} == {
        "recovered", "no_replacement",
    }


def test_only_interior_contours_from_the_same_model_prevent_retry(tmp_path: Path) -> None:
    """An overlapping boundary fragment is grouped, but a different model cannot replace it."""
    def sample(name: str, bounds: tuple[int, int, int, int]) -> PreparedSample:
        roi = box(*bounds)
        seed = Seed(name, 1, roi.centroid)
        chip = Chip("chip", name, "grid", tmp_path, roi, from_origin(*bounds[:2], 1, 1), 20, 20)
        return PreparedSample(seed, tmp_path, roi, (), (chip,))

    original = sample("original", (0, 0, 20, 20))
    neighbour = sample("neighbour", (-10, -5, 10, 15))

    def mask(name: str, source: PreparedSample, model: str, bounds: tuple[int, int, int, int]) -> Segmentation:
        geometry = box(*bounds)
        return Segmentation(
            name, name, source.sample_id, "chip", "grid", geometry, geometry.area, proposal_model=model,
        )

    fragment = mask("fragment", original, "solarseg", (0, 4, 4, 8))
    replica = mask("replica", original, "solarseg", (0, 4, 3, 8))
    other_model = mask("other", neighbour, "deeppvmapper", (-2, 4, 4, 8))
    complete = mask("complete", neighbour, "solarseg", (-2, 4, 4, 8))
    matching = {"edge_margin": 1, "minimum_coverage": 0.8, "max_area_ratio": 4}
    queue = plan_roi_retries([original, neighbour], [replica, fragment, other_model], **matching)
    assert len(queue) == 1
    assert queue[0].fragments == [fragment, replica]
    assert plan_roi_retries([original, neighbour], [replica, fragment, complete], **matching) == []
