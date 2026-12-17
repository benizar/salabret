"""Tests for smoke-test configuration and shared-engine dispatch."""

from pathlib import Path
from typing import Any

import pytest
import yaml
from shapely.geometry import box

from salabret_pipeline import project_test
from salabret_pipeline.preparation import load_seed_candidates, select_seeds
from salabret_pipeline.project import (
    REPOSITORY_ROOT,
    ProjectContext,
    RunSpec,
    initialize_project,
)
from salabret_pipeline.types import Consensus, Detection, Segmentation


def test_test_yaml_merges_overrides_and_owns_selection(tmp_path: Path) -> None:
    """Test settings override a copy of project config and normalize selection."""
    context = initialize_project("merge-test", projects_root=tmp_path / "projects")
    context.layout.test_config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "test": {"id": "small"},
                "overrides": {
                    "pipeline": {
                        "imagery": {"provider": "test-provider"},
                        "models": ["solarseg"],
                    }
                },
                "selection": {"count": 2, "source_fids": [11, 11, 12]},
                "run": {"prepare_only": True},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    test_context, spec = project_test.load_project_test(context)

    assert test_context.pipeline_config["imagery"]["provider"] == "test-provider"
    assert context.pipeline_config["imagery"]["provider"] == "replace-me"
    assert spec == RunSpec(
        run_id="small",
        count=2,
        source_fids=(11, 12),
        model_names=("solarseg",),
        prepare_only=True,
        visual_limit=50,
        run_kind="project_test",
    )


def test_project_test_dispatches_to_the_full_project_engine(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Smoke tests must not maintain a separate execution implementation."""
    context = initialize_project("same-engine", projects_root=tmp_path / "projects")
    captured: dict[str, Any] = {}

    def fake_run_project(
        received_context: ProjectContext,
        received_spec: RunSpec,
    ) -> dict[str, Any]:
        captured["context"] = received_context
        captured["spec"] = received_spec
        return {"engine": "project"}

    monkeypatch.setattr(project_test, "run_project", fake_run_project)

    result = project_test.run_project_test(context, count=3, run_id="selected")

    assert result == {"engine": "project"}
    assert captured["context"].root == context.root
    assert captured["spec"].count == 3
    assert captured["spec"].run_id == "selected"
    assert captured["spec"].run_kind == "project_test"


@pytest.mark.parametrize('gallery_limit', [0, 3])
def test_run_manifest_records_all_operators_and_final_hardware_peaks(
    tmp_path: Path,
    monkeypatch,
    gallery_limit: int,
) -> None:
    """The final metadata write is canonical and refreshes peak memory values."""
    context = initialize_project("metadata", projects_root=tmp_path / "projects")
    captured: dict[str, Any] = {}

    monkeypatch.setattr(project_test, "prepare_samples", lambda *_args, **_kwargs: ([], {}))
    monkeypatch.setattr(
        project_test,
        "_hardware_metadata",
        lambda _device: {
            "system_ram_bytes": 16 * 1024**3,
            "gpus": [
                {"index": 0, "name": "Test GPU", "total_vram_bytes": 8 * 1024**3}
            ],
        },
    )

    def refresh_hardware(metadata: dict[str, Any]) -> None:
        metadata["peak_process_memory_bytes"] = 2 * 1024**3
        metadata["gpus"][0]["peak_memory_allocated_bytes"] = 1024**3

    def write_outputs(output_dir: Path, **kwargs: Any) -> Path:
        captured["manifest"] = kwargs["manifest"]
        return output_dir / "review.gpkg"

    monkeypatch.setattr(project_test, "_refresh_peak_hardware_metadata", refresh_hardware)
    monkeypatch.setattr(project_test, "write_project_outputs", write_outputs)
    def render(output_dir: Path, *_args, **kwargs) -> Path:
        assert gallery_limit and kwargs['max_cases'] == gallery_limit
        return output_dir / 'index.html'

    monkeypatch.setattr(project_test, 'render_gallery', render)
    monkeypatch.setattr(project_test, "write_run_metadata", lambda *_args: None)
    monkeypatch.setattr(project_test, "_git_revision", lambda: "test-revision")

    stages = []
    result = project_test.run_project(
        context,
        RunSpec(
            run_id="metadata",
            prepare_only=True,
            operators=("first", "second"),
            visual_limit=gallery_limit,
        ),
        progress=lambda key, completed, total, message: stages.append((key, completed, total)),
    )

    manifest = captured["manifest"]
    assert manifest["run"]["operators"] == ["first", "second"]
    assert "operator" not in manifest["run"]
    assert ('gallery' in [s[0] for s in stages]) == bool(gallery_limit)
    assert stages[-1] == ('finished', len(stages)-1, len(stages)-1)
    assert bool(result['gallery_path']) == bool(gallery_limit)
    assert manifest['run']['gallery']['max_cases'] == gallery_limit
    if not gallery_limit:
        assert not (result['output_dir'] / 'qa').exists()
    assert manifest["hardware"]["system_ram_bytes"] == 16 * 1024**3
    assert manifest["hardware"]["peak_process_memory_bytes"] == 2 * 1024**3
    assert manifest["hardware"]["gpus"][0]["peak_memory_allocated_bytes"] == 1024**3


def test_run_project_keeps_zero_shot_models_out_of_sam_prompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero-shot models may validate, but only specialized prompts reach SAM2."""
    context = initialize_project("model-roles", projects_root=tmp_path / "projects")
    context = context.with_overrides({"pipeline": {"vocabulary": {
        "positive_labels": ["solar panel array"], "negative_labels": ["shadow"],
    }}})
    proposal = Detection(
        detection_id="solar-1",
        sample_id="sample-1",
        chip_id="solar-chip-1",
        building_id="context-grid",
        model="solarseg",
        label="photovoltaic panel",
        score=0.8,
        bbox_px=(1, 1, 5, 5),
        geometry=box(1, 1, 5, 5),
        image_width=10,
        image_height=10,
        appearance={"nms_kept": True, "clear_proposal_score": 0.7},
    )
    evidence = Detection(
        detection_id="owl-solar-1",
        sample_id="sample-1",
        chip_id="solar-chip-1",
        building_id="context-grid",
        model="owlv2",
        label="solar panel array",
        score=0.7,
        bbox_px=(1, 1, 5, 5),
        geometry=proposal.geometry,
        image_width=10,
        image_height=10,
        appearance={
            "validation_source_detection_id": proposal.detection_id,
            "validation_accepted": True,
        },
    )
    consensus = Consensus(
        consensus_id="solar-consensus-1",
        sample_id="sample-1",
        chip_id="solar-chip-1",
        building_id="context-grid",
        detection_ids=(proposal.detection_id, evidence.detection_id),
        models=("owlv2", "solarseg"),
        bbox_px=proposal.bbox_px,
        geometry=proposal.geometry,
        mean_iou=1,
        max_iom=1,
        is_consensus=True,
        prompt_strategy="proposal_detection",
        prompt_detection_id=proposal.detection_id,
    )
    captured: dict[str, Any] = {}

    monkeypatch.setattr(
        project_test,
        "prepare_samples",
        lambda *_args, **_kwargs: ([], {}),
    )

    def run_detectors(
        _samples: list[object],
        model_names: list[str],
        **_kwargs: object,
    ) -> tuple[list[Detection], dict[str, object]]:
        assert model_names == ["solarseg"]
        return [proposal], {"solarseg": {"status": "ok"}}

    def validate(
        _samples: list[object],
        detections: list[Detection],
        *,
        config: dict[str, Any],
        **_kwargs: object,
    ) -> tuple[list[Detection], dict[str, object]]:
        assert detections == [proposal]
        assert config["proposal_models"] == ["solarseg"]
        assert config["model"] == "owlv2"
        return [evidence], {"status": "ok"}

    def cluster(
        detections: list[Detection],
        **kwargs: object,
    ) -> list[Consensus]:
        assert detections == [proposal, evidence]
        assert kwargs["proposal_models"] == ("solarseg",)
        assert kwargs["support_models"] == ("owlv2",)
        return [consensus]

    def run_sam2(
        _samples: list[object],
        consensuses: list[Consensus],
        **kwargs: object,
    ) -> tuple[list[Segmentation], dict[str, object]]:
        captured["sam_consensuses"] = consensuses
        captured["prompt_models"] = kwargs["prompt_models"]
        captured["sam_detections"] = kwargs["detections"]
        return [], {"status": "skipped", "reason": "test"}

    def write_outputs(output_dir: Path, **kwargs: object) -> Path:
        captured["proposal_models"] = kwargs["proposal_models"]
        captured["manifest"] = kwargs["manifest"]
        return output_dir / "review.gpkg"

    monkeypatch.setattr(project_test, "run_detectors", run_detectors)
    monkeypatch.setattr(project_test, "validate_proposal_groups", validate)
    monkeypatch.setattr(project_test, "cluster_proposals", cluster)
    monkeypatch.setattr(project_test, "run_sam2", run_sam2)
    monkeypatch.setattr(project_test, "_hardware_metadata", lambda _device: {})
    monkeypatch.setattr(
        project_test,
        "_refresh_peak_hardware_metadata",
        lambda _data: None,
    )
    monkeypatch.setattr(project_test, "write_project_outputs", write_outputs)
    monkeypatch.setattr(
        project_test,
        "render_gallery",
        lambda output_dir, *_args, **_kwargs: output_dir,
    )
    monkeypatch.setattr(project_test, "write_run_metadata", lambda *_args: None)
    monkeypatch.setattr(project_test, "_git_revision", lambda: "test-revision")

    project_test.run_project(
        context,
        RunSpec(
            run_id="model-roles",
            model_names=("solarseg", "owlv2"),
        ),
    )

    assert captured["prompt_models"] == ("solarseg",)
    assert captured["sam_consensuses"] == [consensus]
    assert captured["sam_detections"] == [proposal, evidence]
    assert captured["proposal_models"] == ("solarseg",)
    assert captured["manifest"]["model_roles"] == {
        "proposal": ["solarseg"],
        "validator": [],
        "evidence": ["owlv2"],
    }


def test_hardware_metadata_combines_portable_system_cpu_and_gpu_probes(
    monkeypatch,
) -> None:
    """Hardware metadata keeps byte units and explicit physical/logical counts."""
    from salabret_pipeline.runtime import hardware
    monkeypatch.setattr(hardware, "_system_memory_bytes", lambda: 32 * 1024**3)
    monkeypatch.setattr(
        hardware,
        "_cpu_metadata",
        lambda: {
            "cpu_model": "Test CPU",
            "physical_cpu_count": 2,
            "physical_core_count": 16,
        },
    )
    monkeypatch.setattr(
        hardware,
        "_gpu_metadata",
        lambda: {
            "cuda_available": True,
            "cuda_device_count": 1,
            "gpus": [
                {"index": 0, "name": "Test GPU", "total_vram_bytes": 12 * 1024**3}
            ],
        },
    )
    monkeypatch.setattr(hardware.os, "cpu_count", lambda: 32)

    metadata = project_test._hardware_metadata("cuda")

    assert metadata["system_ram_bytes"] == 32 * 1024**3
    assert metadata["cpu_model"] == "Test CPU"
    assert metadata["physical_cpu_count"] == 2
    assert metadata["physical_core_count"] == 16
    assert metadata["logical_cpu_count"] == 32
    assert metadata["gpus"] == [
        {"index": 0, "name": "Test GPU", "total_vram_bytes": 12 * 1024**3}
    ]


def test_run_outputs_require_explicit_overwrite(tmp_path: Path) -> None:
    """A run cannot silently replace its review package or other outputs."""
    output_dir = tmp_path / "run"
    cache_file = output_dir / "cache" / "context.tif"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_bytes(b"cache")
    workspace = output_dir / "review.gpkg"
    workspace.write_bytes(b"reviewed")
    gallery = output_dir / "qa"
    gallery.mkdir()
    (gallery / "case.png").write_bytes(b"gallery")

    with pytest.raises(FileExistsError, match="(?i)enable overwrite explicitly"):
        project_test._prepare_run_output_dir(output_dir, overwrite=False)

    assert workspace.read_bytes() == b"reviewed"
    assert cache_file.read_bytes() == b"cache"

    project_test._prepare_run_output_dir(output_dir, overwrite=True)

    assert not workspace.exists()
    assert not gallery.exists()
    assert cache_file.read_bytes() == b"cache"


@pytest.mark.parametrize(
    "manifest_content",
    ["run:\n  started_at: '2026-08-30T10:00:00+00:00'\n", "run: [broken\n"],
    ids=["incomplete", "invalid"],
)
def test_project_execution_recovers_managed_interrupted_outputs_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest_content: str,
) -> None:
    """A subsequent project run cleans partial outputs but reuses preparation caches."""
    context = initialize_project("recoverable", projects_root=tmp_path / "projects")
    output_dir = context.layout.dist_dir
    cache_file = context.layout.cache_dir / "seed-000001" / "context.tif"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_bytes(b"valid prepared context")
    unmanaged = output_dir / "keep.txt"
    unmanaged.write_text("not a managed run output", encoding="utf-8")
    (output_dir / "review.gpkg").write_bytes(b"partial workspace")
    (output_dir / "run.yaml").write_text(manifest_content, encoding="utf-8")
    (output_dir / "qa").mkdir()
    (output_dir / "qa" / "partial.png").write_bytes(b"partial gallery")

    def prepare(
        *_args: object,
        **_kwargs: object,
    ) -> tuple[list[object], dict[str, object]]:
        assert _kwargs["overwrite"] is False
        assert not (output_dir / "review.gpkg").exists()
        assert not (output_dir / "run.yaml").exists()
        assert not (output_dir / "qa").exists()
        assert cache_file.read_bytes() == b"valid prepared context"
        assert unmanaged.is_file()
        return [], {}

    def write_outputs(path: Path, **_kwargs: object) -> Path:
        workspace = path / "review.gpkg"
        workspace.write_bytes(b"new workspace")
        return workspace

    def write_metadata(
        _workspace: Path,
        manifest_path: Path,
        manifest: dict[str, object],
    ) -> None:
        manifest_path.write_text(
            yaml.safe_dump(manifest, sort_keys=False),
            encoding="utf-8",
        )

    monkeypatch.setattr(project_test, "prepare_samples", prepare)
    monkeypatch.setattr(project_test, "_hardware_metadata", lambda _device: {})
    monkeypatch.setattr(
        project_test,
        "_refresh_peak_hardware_metadata",
        lambda _data: None,
    )
    monkeypatch.setattr(project_test, "write_project_outputs", write_outputs)
    monkeypatch.setattr(
        project_test,
        "render_gallery",
        lambda path, *_args, **_kwargs: path,
    )
    monkeypatch.setattr(project_test, "write_run_metadata", write_metadata)
    monkeypatch.setattr(project_test, "_git_revision", lambda: "test-revision")

    result = project_test.run_project(
        context,
        RunSpec(run_id="recoverable", prepare_only=True),
    )

    assert result["geopackage_path"].read_bytes() == b"new workspace"
    assert project_test.completed_project_manifest(output_dir) is not None
    assert cache_file.read_bytes() == b"valid prepared context"
    assert unmanaged.read_text(encoding="utf-8") == "not a managed run output"


def test_completed_project_execution_cannot_replace_outputs(tmp_path: Path) -> None:
    """A valid final manifest makes the persistent execution immutable."""
    context = initialize_project("immutable", projects_root=tmp_path / "projects")
    context.layout.dist_dir.mkdir(parents=True, exist_ok=True)
    (context.layout.dist_dir / "run.yaml").write_text(
        "run:\n  completed_at: '2026-08-30T10:00:00+00:00'\n",
        encoding="utf-8",
    )

    with pytest.raises(FileExistsError, match="duplicate the project"):
        project_test.run_project(context, RunSpec(run_id="immutable"))
    with pytest.raises(ValueError, match="duplicate the project"):
        RunSpec(run_id="immutable", overwrite=True)


def test_project_test_requires_the_canonical_test_schema(tmp_path: Path) -> None:
    """Legacy name-only test files fail before project execution."""
    context = initialize_project("test-schema", projects_root=tmp_path / "projects")
    context.layout.test_config_path.write_text(
        yaml.safe_dump({"name": "legacy"}),
        encoding="utf-8",
    )

    try:
        project_test.load_project_test(context)
    except ValueError as error:
        assert "schema_version" in str(error)
    else:
        raise AssertionError("Expected a legacy test schema to be rejected")


def test_repository_test_is_self_contained_under_root_sandbox() -> None:
    """The canonical 50-point test cannot write or read outside the repository."""
    context, spec = project_test.load_repository_test()

    assert context.root == REPOSITORY_ROOT
    assert spec.run_kind == "repository_test"
    assert spec.count == 50
    assert spec.selection_strategy == "random"
    assert spec.random_seed == 20260823
    assert context.configured_path("output_dir") == (
        REPOSITORY_ROOT / "sandbox" / "repository-tests"
    )
    assert context.resolve_input_path(context.pipeline_config["source"]["path"]) == (
        REPOSITORY_ROOT
        / "res"
        / "data"
        / "gpkg"
        / "prosumers-tgn-photointerpretation-2024.gpkg"
    )


def test_single_location_repository_test_has_one_fixed_seed() -> None:
    """The quick repository smoke test is deterministic and end-to-end."""
    context, spec = project_test.load_repository_test(
        "tests/repository/single-location/test.yaml"
    )

    assert context.root == REPOSITORY_ROOT
    assert spec.run_kind == "repository_test"
    assert spec.run_id == "single-location"
    assert spec.count == 1
    assert spec.source_fids == (15420,)
    assert spec.visual_limit == 1


def test_hundred_seed_repository_test_is_clustered_by_municipality() -> None:
    """The large repository test deterministically exercises real grouping."""
    context, spec = project_test.load_repository_test(
        "tests/repository/hundred-clustered/test.yaml"
    )

    assert spec.run_id == "hundred-clustered"
    assert spec.count == 100
    assert spec.selection_strategy == "source_order"
    assert dict(spec.source_filters) == {"municipality": "Vila-seca"}
    assert spec.visual_limit == 100
    assert context.config["test"]["focus"]["large_building"] == {
        "source_fid": 15767,
        "building_id": "icgc-1058489",
        "observed_area_m2": 4154.2,
    }
    source = context.pipeline_config["source"]
    selected = select_seeds(
        load_seed_candidates(
            context.resolve_input_path(source["path"]),
            source["layer"],
            source_crs=source["crs"],
            target_crs=context.pipeline_config["imagery"]["crs"],
            attribute_filters=dict(spec.source_filters),
        ),
        count=spec.count,
        strategy=spec.selection_strategy,
    )
    selected_fids = {seed.source_fid for seed in selected}
    assert len(selected) == 100
    assert {15444, 15771, 15445, 15785, 15767}.issubset(selected_fids)


def test_consolidation_deduplicates_masks_across_samples() -> None:
    """Overlapping seed searches must not create duplicate installations."""
    first = Segmentation(
        mask_id="mask-a",
        consensus_id="consensus-a",
        sample_id="sample-a",
        chip_id="chip-a",
        building_id="building-a",
        geometry=box(0, 0, 10, 10),
        area_m2=100.0,
    )
    second = Segmentation(
        mask_id="mask-b",
        consensus_id="consensus-b",
        sample_id="sample-b",
        chip_id="chip-b",
        building_id="building-b",
        geometry=box(0.1, 0.1, 9.9, 9.9),
        area_m2=96.04,
    )

    deduplicated = project_test.deduplicate_segmentations(
        [first, second],
        crs="EPSG:25831",
    )
    installations = project_test.consolidate_segmentations(
        [first, second],
        crs="EPSG:25831",
    )

    assert len(deduplicated) == 1
    assert deduplicated[0].representative.record_id == "mask-a"
    assert len(installations) == 1
    assert {
        item.seed_id for item in installations[0].lineage
    } == {"sample-a", "sample-b"}


def test_consolidation_can_keep_overlapping_proposal_models_separate() -> None:
    """Comparison mode deduplicates crops within, but never across, models."""
    masks = [
        Segmentation(
            mask_id="solar-a",
            consensus_id="solar-consensus-a",
            sample_id="sample-a",
            chip_id="chip-a",
            building_id="context-grid",
            geometry=box(0, 0, 10, 10),
            area_m2=100.0,
            proposal_model="solarseg",
        ),
        Segmentation(
            mask_id="solar-b",
            consensus_id="solar-consensus-b",
            sample_id="sample-b",
            chip_id="chip-b",
            building_id="context-grid",
            geometry=box(0.1, 0.1, 9.9, 9.9),
            area_m2=96.04,
            proposal_model="solarseg",
        ),
        Segmentation(
            mask_id="agademer-a",
            consensus_id="agademer-consensus-a",
            sample_id="sample-a",
            chip_id="chip-c",
            building_id="context-grid",
            geometry=box(0.2, 0.2, 9.8, 9.8),
            area_m2=92.16,
            proposal_model="agademer",
        ),
    ]
    config = {"duplicates": {"scope": "proposal_model"}}

    globally_deduplicated = project_test.deduplicate_segmentations(
        masks,
        crs="EPSG:25831",
    )
    by_model = project_test.deduplicate_segmentations(
        masks,
        crs="EPSG:25831",
        config=config,
    )
    reversed_by_model = project_test.deduplicate_segmentations(
        list(reversed(masks)),
        crs="EPSG:25831",
        config=config,
    )
    installations = project_test.consolidate_segmentations(
        masks,
        crs="EPSG:25831",
        config=config,
    )

    assert len(globally_deduplicated) == 1
    assert len(by_model) == 2
    assert [item.mask_id for item in by_model] == [
        item.mask_id for item in reversed_by_model
    ]
    assert {item.member_ids for item in by_model} == {
        ("agademer-a",),
        ("solar-a", "solar-b"),
    }
    assert {
        tuple(
            sorted({entry.properties["proposal_model"] for entry in item.lineage})
        )
        for item in by_model
    } == {("agademer",), ("solarseg",)}
    assert len(installations) == 1
    assert len(installations[0].part_ids) == 2

    with pytest.raises(ValueError, match="requires proposal_model"):
        project_test.deduplicate_segmentations(
            [masks[0], Segmentation(
                mask_id="unknown-model",
                consensus_id="unknown-consensus",
                sample_id="sample-a",
                chip_id="chip-d",
                building_id="context-grid",
                geometry=box(20, 20, 21, 21),
                area_m2=1.0,
            )],
            crs="EPSG:25831",
            config=config,
        )


def test_complementary_cross_seed_halves_remain_separate_parts() -> None:
    """Partial masks are grouped spatially but never mistaken for duplicates."""
    masks = [
        Segmentation(
            mask_id="left-half",
            consensus_id="left",
            sample_id="sample-a",
            chip_id="chip-a",
            building_id="building-a",
            geometry=box(0, 0, 6, 4),
            area_m2=24.0,
        ),
        Segmentation(
            mask_id="right-half",
            consensus_id="right",
            sample_id="sample-b",
            chip_id="chip-b",
            building_id="building-b",
            geometry=box(4, 0, 10, 4),
            area_m2=24.0,
        ),
    ]

    deduplicated = project_test.deduplicate_segmentations(
        masks,
        crs="EPSG:25831",
    )
    installations = project_test.consolidate_segmentations(
        masks,
        crs="EPSG:25831",
    )

    assert len(deduplicated) == 2
    assert len(installations) == 1
    assert len(installations[0].part_ids) == 2
