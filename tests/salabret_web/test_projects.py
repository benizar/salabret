"""Tests for editable single-execution web projects."""

from __future__ import annotations

from pathlib import Path
import shutil

import fiona
import pytest
import yaml
from shapely.geometry import Point, box, mapping

from salabret_pipeline.project import RunSpec, initialize_project
from salabret_pipeline.types import Seed
import salabret_pipeline.config as model_config
from salabret_web.projects import (
    clone_project,
    create_project,
    delete_project,
    preflight_new_project_draft,
    preflight_project,
    preview_project,
    project_descriptor,
    project_execution,
)


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "slug": "new-project",
        "name": "New project",
        "description": "Created through the workbench",
        "source_path": "repository://res/data/seeds.gpkg",
        "source_layer": "seeds",
        "source_crs": "EPSG:25831",
        "selection_mode": "all",
        "selection_strategy": "source_order",
        "random_seed": 0,
        "source_filters": {},
        "imagery_type": "coord_1k_wms",
        "imagery_name": "ortho-2024",
        "imagery_crs": "EPSG:25831",
        "imagery_provider": "Imagery provider",
        "imagery_product": "Orthophoto",
        "imagery_year": 2024,
        "imagery_attribution": "Provider attribution",
        "imagery_license": "CC-BY-4.0",
        "resolution_m": 0.25,
        "context_size_m": 128,
        "minimum_coverage": 0.99,
        "wms_url": "https://example.test/wms",
        "wms_layer": "ortho",
        "wms_version": "1.3.0",
        "parcel_source": "disabled",
        "building_source": "disabled",
        "models": [],
        "proposal_model": "solarseg",
        "automatic_review": True,
        "validator_model": "owlv2",
        "vocabulary": {
            "positive_labels": ["photovoltaic rows"],
            "negative_labels": ["roof shadow", "skylight"],
        },
        "model_settings": {},
        "device": "cpu",
        "operators": [],
        "prepare_only": False,
        "visual_limit": 20,
    }
    payload.update(overrides)
    return payload


def test_create_mgrs_project_preserves_explicit_southern_crs(tmp_path: Path) -> None:
    """The web flow must persist MGRS settings without assuming Catalonia."""
    context = create_project(tmp_path / "projects", _payload(
        imagery_type="mgrs_1k_wms", imagery_crs="EPSG:32755",
    ))
    source = context.pipeline_config["imagery"]["sources"][0]
    assert source["type"] == "mgrs_1k_wms"
    assert source["crs"] == "EPSG:32755"
    assert source["cache_root"] == "repository://sandbox/imagery-cache"
    assert source["tile_resolution_m"] == 0.25
    assert project_descriptor(context)["imagery"]["source_type"] == "mgrs_1k_wms"


def test_web_can_save_a_model_registered_only_in_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registering another class needs no changes to web model allowlists."""
    root = model_config.PROJECT_ROOT
    registry = tmp_path / "registry"
    shutil.copytree(root / "modules", registry / "modules")
    shutil.copytree(root / "res/catalogs", registry / "res/catalogs")
    definition = model_config.load_model_config("solarseg")
    definition["module"] = "bicycle-racks"
    definition["model_name"] = "example/bicycle-racks"
    definition["project_model"]["label"] = "Bicycle racks"
    path = registry / "modules/bicycle-racks/config.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(definition), encoding="utf-8")
    monkeypatch.setattr(model_config, "PROJECT_ROOT", registry)
    context = create_project(tmp_path / "projects", _payload(
        proposal_model="bicycle-racks", vocabulary={
            "positive_labels": ["bicycle rack"], "negative_labels": ["fence"],
        },
    ))
    assert context.pipeline_config["models"] == ["bicycle-racks"]
    assert context.pipeline_config["vocabulary"]["positive_labels"] == ["bicycle rack"]


def test_web_requires_an_explicit_proposal_model(tmp_path: Path) -> None:
    """An empty selection must not silently pick a photovoltaic checkpoint."""
    with pytest.raises(ValueError, match="At least one proposal model"):
        create_project(tmp_path / "projects", _payload(proposal_model="", models=[]))


def test_create_project_writes_one_editable_execution_config(tmp_path: Path) -> None:
    """The web payload persists all controls without a nested run identity."""
    root = tmp_path / "projects"

    context = create_project(root, _payload())
    descriptor = project_descriptor(context)

    assert context.root == root / "new-project"
    assert descriptor["imagery"]["source_type"] == "coord_1k_wms"
    imagery_source = context.pipeline_config["imagery"]["sources"][0]
    assert imagery_source["cache_root"] == "repository://sandbox/imagery-cache"
    assert imagery_source["tile_resolution_m"] == 0.25
    assert descriptor["models"] == ["solarseg"]
    assert descriptor["model_roles"] == {
        "proposal": ["solarseg"],
        "validator": [],
        "evidence": [],
    }
    assert descriptor["proposal_validation"] == {"enabled": False}
    assert context.pipeline_config["agreement"]["strategy"] == "proposal_support"
    assert context.pipeline_config["agreement"]["min_models"] == 1
    assert descriptor["vocabulary"]["positive_labels"] == ["photovoltaic rows"]
    assert descriptor["crop_profiles"]["solarseg"] == {
        "strategy": "regular_grid",
        "size_m": 80.0,
        "overlap_m": 32.0,
    }
    assert "chips" not in context.pipeline_config
    assert descriptor["run"] == {
        "device": "cpu",
        "operators": [],
        "prepare_only": False,
        "visual_limit": 20,
    }
    assert "run_id" not in descriptor["run"]
    assert project_execution(context) is None
    assert not list(root.glob(".create-*"))


def test_web_uses_model_owned_crops_independent_of_imagery_resolution(
    tmp_path: Path,
) -> None:
    """The workbench cannot reintroduce one crop shared by every model."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            slug="model-crops",
            resolution_m=0.3,
        ),
    )

    assert "chips" not in context.pipeline_config
    assert project_descriptor(context)["crop_profiles"]["solarseg"] == {
        "strategy": "regular_grid",
        "size_m": 80.0,
        "overlap_m": 32.0,
    }


def test_project_model_vocabulary_is_global_and_gui_settings_strip_overrides(
    tmp_path: Path,
) -> None:
    """GUI saves preserve model parameters but enforce the global vocabulary."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            models=["groundingdino", "yoloworld"],
            model_settings={
                "groundingdino": {"box_threshold": 0.31},
                "yoloworld": {
                    "validator_score_threshold": 0.04,
                    "vocabulary": {"positive_labels": ["PV module grid"]},
                },
            },
        ),
    )

    descriptor = project_descriptor(context)

    assert descriptor["model_roles"] == {
        "proposal": ["solarseg"],
        "validator": [],
        "evidence": ["groundingdino", "yoloworld"],
    }
    assert descriptor["effective_model_settings"]["groundingdino"][
        "vocabulary_source"
    ] == "project"
    assert descriptor["effective_model_settings"]["groundingdino"][
        "parameters"
    ]["box_threshold"] == 0.31
    assert descriptor["effective_model_settings"]["yoloworld"]["vocabulary"] == {
        "positive_labels": ["photovoltaic rows"],
        "negative_labels": ["roof shadow", "skylight"],
    }
    assert descriptor["effective_model_settings"]["yoloworld"][
        "vocabulary_source"
    ] == "project"
    assert "vocabulary" not in descriptor["model_settings"]["yoloworld"]
    assert descriptor["model_settings"]["yoloworld"] == {
        "validator_score_threshold": 0.04
    }
    assert descriptor["proposal_validation"] == {"enabled": False}
    assert context.pipeline_config["agreement"]["min_models"] == 2


def test_project_supports_multiple_specialized_proposal_models(
    tmp_path: Path,
) -> None:
    """Calibration projects can compare proposal models on their own crops."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            proposal_models=["solarseg", "agademer", "deeppvmapper"],
            models=["solarseg", "agademer", "deeppvmapper", "omdet"],
        ),
    )

    descriptor = project_descriptor(context)

    assert descriptor["models"] == [
        "solarseg",
        "agademer",
        "deeppvmapper",
        "omdet",
    ]
    assert descriptor["model_roles"] == {
        "proposal": ["solarseg", "agademer", "deeppvmapper"],
        "validator": [],
        "evidence": ["omdet"],
    }
    assert context.pipeline_config["agreement"]["min_models"] == 2


def test_project_persists_balanced_stratified_selection(tmp_path: Path) -> None:
    """The web contract exposes stratification only for finite random samples."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            selection_mode="count",
            count=30,
            selection_strategy="random",
            random_seed=7,
            stratify_by="municipality",
        ),
    )

    assert project_descriptor(context)["selection"] == {
        "count": 30,
        "strategy": "random",
        "stratify_by": "municipality",
        "random_seed": 7,
        "source_fids": [],
        "filters": {},
    }
    with pytest.raises(ValueError, match="finite count and random strategy"):
        create_project(
            tmp_path / "other-projects",
            _payload(stratify_by="municipality"),
        )


def test_preview_preserves_source_fields_and_identifies_stale_results(
    tmp_path: Path,
) -> None:
    """Legacy preview never replaces the project or results, including when hashes differ."""
    context = create_project(tmp_path / "projects", _payload())
    config = context.config
    config["pipeline"]["imagery"]["published_at"] = "2026-08-25"
    config["pipeline"]["imagery"]["sources"][0]["retry_total"] = 9
    config["pipeline"]["parcels"]["custom_option"] = "preserved"
    config["pipeline"]["buildings"]["custom_option"] = "preserved"
    context = type(context)(context.layout, config)
    output_dir = context.configured_path("output_dir")
    output_dir.mkdir(exist_ok=True)
    (output_dir / "run.yaml").write_text(
        "run:\n"
        "  completed_at: '2026-08-30T10:00:00+00:00'\n"
        f"  project_config_sha256: {context.config_sha256}\n",
        encoding="utf-8",
    )

    updated = preview_project(context, _payload(name="Renamed project"))

    assert project_descriptor(updated)["name"] == "Renamed project"
    assert updated.pipeline_config["imagery"]["published_at"] == "2026-08-25"
    assert updated.pipeline_config["imagery"]["sources"][0]["retry_total"] == 9
    assert updated.pipeline_config["parcels"]["custom_option"] == "preserved"
    assert updated.pipeline_config["buildings"]["custom_option"] == "preserved"
    assert project_execution(updated)["state"] == "stale"
    assert (output_dir / "run.yaml").is_file()
    assert not list(updated.root.glob(".project-*.yaml"))

    with pytest.raises(ValueError, match="slug cannot be changed"):
        preview_project(updated, _payload(slug="different"))
    assert project_descriptor(updated)["name"] == "Renamed project"


def test_project_draft_preview_never_replaces_saved_yaml(tmp_path: Path) -> None:
    """Draft validation can build a complete RunSpec without mutating the project."""
    context = create_project(tmp_path / "projects", _payload())
    original = context.layout.config_path.read_bytes()

    preview = preview_project(context, _payload(name="Unsaved experiment"))
    spec = RunSpec.from_config(preview.config)

    assert preview.config["project"]["name"] == "Unsaved experiment"
    assert spec.model_names == ("solarseg",)
    assert context.layout.config_path.read_bytes() == original


def test_legacy_project_operator_reads_and_updates_as_canonical_list(
    tmp_path: Path,
) -> None:
    """Web reads scalar project identity but persists only the operators key."""
    context = create_project(tmp_path / "projects", _payload())
    config = context.config
    config["run"].pop("operators")
    config["run"]["operator"] = " legacy operator "
    context = type(context)(context.layout, config)

    assert project_descriptor(context)["run"]["operators"] == ["legacy operator"]
    assert project_descriptor(context)['team'] == []
    team_edit = _payload(team=['Arnau', 'Marta'])
    del team_edit['operators']
    revised = preview_project(context, team_edit)
    assert project_descriptor(revised)['team'] == ['Arnau','Marta'] and revised.config['run']['operators'] == ['legacy operator']
    updated = preview_project(
        context,
        _payload(operators=["first operator", "second operator"]),
    )
    persisted = updated.config["run"]

    assert persisted["operators"] == ["first operator", "second operator"]
    assert "operator" not in persisted
    with pytest.raises(ValueError, match="Duplicate"):
        preview_project(context, _payload(operators=["same", " same "]))


def test_new_project_draft_preflight_leaves_no_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validating a new draft does not claim its final project directory."""
    projects_root = tmp_path / "projects"
    monkeypatch.setattr(
        "salabret_web.project_services.preflight.load_seed_candidates",
        lambda *_args, **_kwargs: [Seed("seed-1", 1, Point(0, 0))],
    )

    result = preflight_new_project_draft(projects_root, _payload())

    assert result["selected_seed_count"] == 1
    assert not (projects_root / "new-project").exists()
    assert not list(projects_root.glob(".preview-*"))


def test_clone_project_preserves_configuration_without_managed_outputs(
    tmp_path: Path,
) -> None:
    """An experiment clone starts from identical settings and a clean result."""
    projects_root = tmp_path / "projects"
    context = create_project(projects_root, _payload())
    context.configured_path("output_dir").mkdir(exist_ok=True)
    (context.configured_path("output_dir") / "run.yaml").write_text(
        "run: {}\n",
        encoding="utf-8",
    )

    cloned = clone_project(
        context,
        projects_root,
        {
            "slug": "sample-experiment",
            "name": "Sample experiment",
            "description": "Alternative model settings",
        },
    )

    assert cloned.project_slug == "sample-experiment"
    assert cloned.config["project"] == {
        "slug": "sample-experiment",
        "name": "Sample experiment",
        "description": "Alternative model settings",
        "team": [],
    }
    assert cloned.data_only and cloned.pipeline_config['models'] == []
    assert cloned.pipeline_config['source'] == context.pipeline_config['source']
    assert cloned.pipeline_config['imagery'] == context.pipeline_config['imagery']
    assert not (cloned.configured_path("output_dir") / "run.yaml").exists()


def test_preflight_reports_selection_pixels_and_vocabulary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preflight explains the saved single execution before launch."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            models=["groundingdino"],
            resolution_m=0.3,
            source_filters={
                "active": {"operator": "=", "value": True},
                "score": {"operator": ">=", "value": 0.8},
            }
        ),
    )
    monkeypatch.setattr(
        "salabret_web.project_services.preflight.load_seed_candidates",
        lambda *_args, **_kwargs: [
            Seed("seed-1", 1, Point(0, 0)),
            Seed("seed-2", 2, Point(1, 1)),
        ],
    )

    result = preflight_project(context, RunSpec.from_config(context.config))
    checks = {check["name"]: check for check in result["checks"]}

    assert result["ready"] is True
    assert result["selected_seed_count"] == 2
    assert "active = true" in checks["selection"]["message"]
    assert "score >= 0.8" in checks["selection"]["message"]
    assert "solarseg: 80 m" in checks["crops"]["message"]
    assert "groundingdino: propostes 96-192 m" in checks["crops"]["message"]
    assert "SolarSeg → 640 px" in checks["models"]["message"]
    assert checks["vocabulary"] == {
        "name": "vocabulary",
        "status": "ok",
        "message": "1 senyal · 2 confusors · 1 model zero-shot",
    }
    model_inputs = {item["model"]: item for item in result["model_inputs"]}
    assert model_inputs["solarseg"] == {
        "model": "solarseg",
        "label": "SolarSeg",
        "imagery_resolution_m": 0.3,
        "crop_strategy": "regular_grid",
        "native_crop": {
            "mode": "fixed",
            "size_px": 267,
            "size_m": 80.0,
            "overlap_m": 32.0,
            "rounding": "nearest",
        },
        "model_input": {
            "mode": "square_resize",
            "width_px": 640,
            "height_px": 640,
        },
        "resampling": {
            "direction": "upscale",
            "factor_min": 2.397,
            "factor_max": 2.397,
        },
    }
    assert model_inputs["groundingdino"]["native_crop"] == {
        "mode": "proposal_range",
        "minimum_size_px": 320,
        "maximum_size_px": 640,
        "minimum_size_m": 96.0,
        "maximum_size_m": 192.0,
        "padding_m": 16.0,
        "rounding": "ceiling",
        "may_exceed_maximum_to_contain_proposal": True,
    }
    assert model_inputs["groundingdino"]["model_input"] == {
        "mode": "short_long_resize",
        "shortest_edge_px": 512,
        "longest_edge_limit_px": 768,
        "effective_square_width_px": 512,
        "effective_square_height_px": 512,
    }
    assert model_inputs["groundingdino"]["resampling"] == {
        "direction": "mixed",
        "upscale_factor_max": 1.6,
        "downscale_factor_max": 1.25,
        "scope": "configured_profile_range",
        "large_proposal_factor": "native_size_px / model_input_px",
        "large_proposal_may_require_downscale": True,
    }
    assert "Preflight fora de línia" in checks["imagery"]["message"]
    assert "sense consulta de xarxa" in checks["imagery"]["message"]
    assert "cobertura mínima 0.99" in checks["imagery"]["message"]
    assert "sense font alternativa" in checks["imagery"]["message"]


@pytest.mark.parametrize(
    ("manifest_content", "expected_state"),
    [
        (None, "incomplete"),
        ("run:\n  started_at: '2026-08-30T10:00:00+00:00'\n", "incomplete"),
        ("run: [broken\n", "invalid"),
        ("run:\n  operators: reviewer\n", "invalid"),
    ],
    ids=[
        "workspace-only",
        "unfinished-manifest",
        "invalid-manifest",
        "invalid-operators",
    ],
)
def test_interrupted_project_is_recoverable_and_never_reviewable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest_content: str | None,
    expected_state: str,
) -> None:
    """Preflight permits recovery only when no valid completion was recorded."""
    context = create_project(tmp_path / "projects", _payload())
    output_dir = context.configured_path("output_dir")
    (output_dir / "review.gpkg").write_bytes(b"partial workspace")
    if manifest_content is not None:
        (output_dir / "run.yaml").write_text(
            manifest_content,
            encoding="utf-8",
        )
    monkeypatch.setattr(
        "salabret_web.project_services.preflight.load_seed_candidates",
        lambda *_args, **_kwargs: [Seed("seed-1", 1, Point(0, 0))],
    )

    execution = project_execution(context)
    preflight = preflight_project(context, RunSpec.from_config(context.config))
    output_check = next(
        check for check in preflight["checks"] if check["name"] == "output"
    )

    assert execution["state"] == expected_state
    assert execution["reviewable"] is False
    assert preflight["ready"] is True
    assert output_check["status"] == "warning"
    assert "recuperable" in output_check["message"]
    assert "només els resultats gestionats" in output_check["message"]
    assert "memòries cau" in output_check["message"]


def test_preflight_validates_local_parcel_path_layer_crs_and_geometry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local extent sources must be usable polygon layers before launch."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            context_source_type="extent_local",
            context_name="Provincial parcels",
            context_path="data/context/parcels.gpkg",
            context_layer="parcels",
            context_id_attribute="reference",
        ),
    )
    data_dir = context.root / "data" / "context"
    data_dir.mkdir(parents=True)
    polygon_path = data_dir / "parcels.gpkg"
    with fiona.open(
        polygon_path,
        "w",
        driver="GPKG",
        layer="parcels",
        schema={"geometry": "Polygon", "properties": {"reference": "str"}},
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(box(0, 0, 10, 10)),
                "properties": {"reference": "parcel-1"},
            }
        )
    point_path = data_dir / "points.gpkg"
    with fiona.open(
        point_path,
        "w",
        driver="GPKG",
        layer="points",
        schema={"geometry": "Point", "properties": {"reference": "str"}},
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(Point(1, 1)),
                "properties": {"reference": "point-1"},
            }
        )
    no_crs_path = data_dir / "no-crs.shp"
    with fiona.open(
        no_crs_path,
        "w",
        driver="ESRI Shapefile",
        schema={"geometry": "Polygon", "properties": {"reference": "str"}},
    ) as sink:
        sink.write(
            {
                "geometry": mapping(box(0, 0, 10, 10)),
                "properties": {"reference": "parcel-1"},
            }
        )
    monkeypatch.setattr(
        "salabret_web.project_services.preflight.load_seed_candidates",
        lambda *_args, **_kwargs: [Seed("seed-1", 1, Point(1, 1))],
    )

    valid = preflight_project(context, RunSpec.from_config(context.config))
    valid_check = next(
        check for check in valid["checks"] if check["name"] == "geometric_context"
    )
    assert valid_check["status"] == "ok"
    assert "Polygon" in valid_check["message"]
    assert "EPSG:25831" in valid_check["message"]

    invalid_sources = [
        ("data/context/missing.gpkg", "parcels"),
        ("data/context/parcels.gpkg", "missing-layer"),
        ("data/context/no-crs.shp", "no-crs"),
        ("data/context/points.gpkg", "points"),
    ]
    for path, layer in invalid_sources:
        invalid = context.with_overrides(
            {
                "pipeline": {
                    "parcels": {
                        **context.pipeline_config["parcels"],
                        "path": path,
                        "layer": layer,
                    }
                }
            }
        )
        result = preflight_project(invalid, RunSpec.from_config(invalid.config))
        check = next(
            item
            for item in result["checks"]
            if item["name"] == "geometric_context"
        )
        assert check["status"] == "error"


def test_project_execution_summarizes_direct_outputs_without_paths(
    tmp_path: Path,
) -> None:
    """A project has zero or one direct execution descriptor."""
    context = create_project(tmp_path / "projects", _payload())
    output_dir = context.root / "dist"
    (output_dir / "review.gpkg").write_bytes(b"workspace")
    (output_dir / "run.yaml").write_text(
        f"""
project: {{slug: new-project, name: New project}}
run:
  created_at: '2026-08-25T12:00:00+00:00'
  started_at: '2026-08-25T12:00:01+00:00'
  completed_at: '2026-08-25T12:00:13+00:00'
  duration_s: 12.5
  operator: reviewer
  device_requested: cpu
  models_requested: [solarseg]
  project_config_sha256: {context.config_sha256}
source:
  selection_count: 12
  selected_seed_count: 12
  analysis_unit_count: 10
  selection_strategy: maximin
  filters: {{municipality: Test}}
imagery: {{provider: ICGC, product: Ortho, year: 2024, source: ortho}}
parcels: {{enabled: true, source: wfs}}
outputs:
  counts: {{samples: 10, review_masks: 8, installation_candidates: 7}}
models:
  solarseg: {{status: ok, device: cpu, time_s: 4.2, detection_count: 9, errors: [hidden]}}
segmenter:
  status: ok
  device: cpu
  time_s: 2.1
  mask_count: 8
  errors: ['/private/model/path']
hardware:
  platform: Test Linux
  machine: x86_64
  logical_cpu_count: 8
  physical_cpu_count: 1
  physical_core_count: 4
  cpu_model: Test CPU
  system_ram_bytes: 17179869184
  peak_process_memory_bytes: 2147483648
  cuda_available: false
  gpus:
    - index: 0
      name: Test GPU
      total_vram_bytes: 8589934592
      peak_memory_allocated_bytes: 1073741824
  secret_path: /private/hardware
""".strip(),
        encoding="utf-8",
    )

    execution = project_execution(context)

    assert execution["state"] == "reviewable"
    assert execution["counts"]["review_masks"] == 8
    assert execution["selection"]["analysis_unit_count"] == 10
    assert execution["model_results"]["solarseg"]["time_s"] == 4.2
    assert execution["started_at"] == "2026-08-25T12:00:01+00:00"
    assert execution["completed_at"] == "2026-08-25T12:00:13+00:00"
    assert execution["operators"] == ["reviewer"]
    assert execution["hardware"] == {
        "platform": "Test Linux",
        "machine": "x86_64",
        "cpu_model": "Test CPU",
        "system_ram_bytes": 17179869184,
        "physical_cpu_count": 1,
        "physical_core_count": 4,
        "logical_cpu_count": 8,
        "peak_process_memory_bytes": 2147483648,
        "cuda_available": False,
        "gpus": [
            {
                "index": 0,
                "name": "Test GPU",
                "total_vram_bytes": 8589934592,
                "peak_memory_allocated_bytes": 1073741824,
            }
        ],
    }
    assert execution["segmenter"] == {
        "status": "ok",
        "device": "cpu",
        "time_s": 2.1,
        "mask_count": 8,
    }
    assert "path" not in str(execution).lower()
    assert "run_id" not in execution


def test_create_project_supports_local_orthophoto_folders(tmp_path: Path) -> None:
    """Local imagery is an explicit alternative to WMS."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            imagery_type="geotiff_collection",
            imagery_folders=["data/orthophotos", "repository://res/ortho"],
        ),
    )

    assert project_descriptor(context)["imagery"]["folders"] == [
        "data/orthophotos",
        "repository://res/ortho",
    ]


def test_project_supports_a_neutral_local_spatial_context(tmp_path: Path) -> None:
    """Context configuration uses a display name and generic local source."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            context_enabled=True,
            context_name="Municipis",
            context_source_type="local",
            context_path="repository://res/data/municipalities.gpkg",
            context_layer="municipalities",
            context_id_attribute="municipality_id",
            context_buffer_m=25,
            context_spatial_predicate="within",
        ),
    )

    spatial_context = context.pipeline_config["spatial_context"]

    assert spatial_context == {
        "enabled": True,
        "name": "Municipis",
        "buffer_m": 25.0,
        "spatial_predicate": "within",
        "source": {
            "type": "local",
            "path": "repository://res/data/municipalities.gpkg",
            "layer": "municipalities",
            "id_attribute": "municipality_id",
        },
    }
    assert project_descriptor(context)["spatial_context"] == spatial_context


def test_project_supports_ogc_api_features_spatial_context(tmp_path: Path) -> None:
    """A remote context collection is independent of WFS layer semantics."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            context_enabled=True,
            context_name="Municipis",
            context_source_type="ogc_api_features",
            context_service_url=(
                "https://example.test/collections/municipalities/items"
            ),
            context_filter="status='active'",
            context_id_attribute="municipality_id",
            context_spatial_predicate="covered_by",
        ),
    )

    assert context.pipeline_config["spatial_context"] == {
        "enabled": True,
        "name": "Municipis",
        "buffer_m": 0.0,
        "spatial_predicate": "covered_by",
        "source": {
            "type": "ogc_api_features",
            "id_attribute": "municipality_id",
            "service_url": (
                "https://example.test/collections/municipalities/items"
            ),
            "filter": "status='active'",
            "limit": 1000,
            "timeout_s": 60,
        },
    }


def test_project_supports_a_fully_configurable_extent_wfs(tmp_path: Path) -> None:
    """An extent WFS uses only user-supplied, domain-neutral fields."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            context_source_type="extent_wfs",
            context_name="Analysis units",
            context_service_url="https://context.example.test/wfs",
            context_layer="context:zones",
            context_buffer_m=25,
            context_margin_m=12,
            context_spatial_predicate="intersects",
            context_attribution="Example provider",
            context_license="ODbL-1.0",
        ),
    )

    descriptor = project_descriptor(context)

    assert descriptor["context_source_type"] == "extent_wfs"
    assert descriptor["spatial_context"]["enabled"] is False
    assert descriptor["parcels"] == {
        "enabled": True,
        "cache_dir": "sandbox/parcel-cache",
        "name": "Analysis units",
        "query_buffer_m": 25.0,
        "context_margin_m": 12.0,
        "max_context_width_px": 4096,
        "max_context_height_px": 4096,
        "attribution": "Example provider",
        "license": "ODbL-1.0",
        "spatial_predicate": "intersects",
        "service_url": "https://context.example.test/wfs",
        "type_name": "context:zones",
        "timeout_s": 60,
        "request_interval_s": 1.0,
    }

    legacy = create_project(
        tmp_path / "legacy-projects",
        _payload(
            context_source_type="cadastral_wfs",
            context_name="Legacy extent",
            context_service_url="https://legacy.example.test/wfs",
            context_layer="legacy:features",
        ),
    )
    assert project_descriptor(legacy)["context_source_type"] == "extent_wfs"


def test_project_supports_local_parcels_for_grouping_and_extent(
    tmp_path: Path,
) -> None:
    """A downloaded vector layer can replace WFS parcel acquisition."""
    context = create_project(
        tmp_path / "projects",
        _payload(
            context_source_type="extent_local",
            context_name="Provincial parcels",
            context_path="data/context/parcels.gpkg",
            context_layer="parcels",
            context_id_attribute="reference",
            context_buffer_m=10,
            context_margin_m=16,
            context_spatial_predicate="covered_by",
            context_attribution="Cadastre snapshot",
            context_license="CC-BY-4.0",
        ),
    )

    descriptor = project_descriptor(context)

    assert descriptor["context_source_type"] == "extent_local"
    assert descriptor["spatial_context"]["enabled"] is False
    assert descriptor["parcels"] == {
        "enabled": True,
        "name": "Provincial parcels",
        "query_buffer_m": 10.0,
        "context_margin_m": 16.0,
        "max_context_width_px": 4096,
        "max_context_height_px": 4096,
        "attribution": "Cadastre snapshot",
        "license": "CC-BY-4.0",
        "spatial_predicate": "covered_by",
        "path": "data/context/parcels.gpkg",
        "layer": "parcels",
        "id_attribute": "reference",
        "crs": "EPSG:25831",
    }


def test_building_acquisition_is_disabled_unless_explicitly_submitted(
    tmp_path: Path,
) -> None:
    """A hidden or omitted building source cannot survive a web save."""
    root = tmp_path / "projects"
    enabled = create_project(
        root,
        _payload(
            building_source="ogc_api_features",
            building_url="https://example.test/collections/buildings/items",
            building_filter="type='building'",
        ),
    )
    payload = _payload()
    payload.pop("building_source")

    updated = preview_project(enabled, payload)

    assert updated.pipeline_config["buildings"]["enabled"] is False


def test_delete_project_removes_only_the_managed_directory(tmp_path: Path) -> None:
    """Deletion removes the complete project while leaving external data alone."""
    root = tmp_path / "projects"
    external = tmp_path / "external.gpkg"
    external.write_bytes(b"external")
    context = initialize_project('new-project', projects_root=root)
    (context.root / "dist" / "result.txt").write_text("result", encoding="utf-8")

    delete_project(root, "new-project")

    assert not context.root.exists()
    assert external.is_file()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"imagery_year": ""}, "imagery_year"),
        ({"minimum_coverage": 1.5}, "minimum_coverage"),
        ({"wms_url": "file:///tmp/ortho"}, "HTTP"),
        (
            {"imagery_type": "geotiff_collection", "imagery_folders": []},
            "at least one raster file or folder",
        ),
        ({"models": ["unknown-model"]}, "Unsupported project models"),
    ],
)
def test_create_project_rejects_invalid_fields_without_partial_directory(
    tmp_path: Path,
    overrides: dict[str, object],
    message: str,
) -> None:
    """Invalid requests leave neither a destination nor a staging scaffold."""
    root = tmp_path / "projects"

    with pytest.raises(ValueError, match=message):
        create_project(root, _payload(**overrides))

    assert not (root / "new-project").exists()
    assert not list(root.glob(".create-*"))
