"""Tests for project layout, configuration, and scaffolding."""

from pathlib import Path

import pytest
import yaml

from salabret_pipeline.project import (
    REPOSITORY_ROOT,
    ProjectContext,
    RunSpec,
    deep_merge,
    initialize_project,
    list_projects,
    validate_project_slug,
)


@pytest.mark.parametrize(
    "slug",
    [
        "Uppercase",
        "has space",
        "has_underscore",
        "../escape",
        "two--hyphens",
        " padded ",
    ],
)
def test_project_slug_rejects_non_portable_names(slug: str) -> None:
    """Project slugs must be safe as one directory component."""
    with pytest.raises(ValueError, match="Project slug"):
        validate_project_slug(slug)


def test_project_paths_are_isolated_by_project_root(tmp_path: Path) -> None:
    """The same configured path must resolve independently per project."""
    first = initialize_project("first", projects_root=tmp_path / "projects")
    second = initialize_project("second", projects_root=tmp_path / "projects")

    assert first.resolve_input_path("data/seeds/seeds.gpkg") == (
        tmp_path / "projects" / "first" / "data" / "seeds" / "seeds.gpkg"
    )
    assert second.resolve_input_path("data/seeds/seeds.gpkg") == (
        tmp_path / "projects" / "second" / "data" / "seeds" / "seeds.gpkg"
    )
    assert first.resolve_input_path(
        "data/seeds/seeds.gpkg"
    ) != second.resolve_input_path(
        "data/seeds/seeds.gpkg"
    )


def test_new_project_has_no_assumed_object_class_or_proposal_model(tmp_path: Path) -> None:
    """Photovoltaic defaults must not leak into a new unrelated task."""
    context = initialize_project("bicycle-parking", projects_root=tmp_path)
    assert context.pipeline_config["models"] == []
    assert context.pipeline_config["vocabulary"] == {
        "positive_labels": [], "negative_labels": [],
    }


def test_managed_paths_cannot_escape_or_be_absolute(tmp_path: Path) -> None:
    """Managed project paths cannot read or write outside the project."""
    context = initialize_project("safe", projects_root=tmp_path / "projects")

    with pytest.raises(ValueError, match="must be relative"):
        context.resolve_path(tmp_path / "outside.tif")
    with pytest.raises(ValueError, match="escapes project root"):
        context.resolve_path("../outside.tif")
    with pytest.raises(ValueError, match="outside project root"):
        context.relative_path(tmp_path / "outside.tif")


def test_input_paths_support_project_external_and_repository_locations(
    tmp_path: Path,
) -> None:
    """Inputs support portable repository URIs and explicit external paths."""
    context = initialize_project("input-paths", projects_root=tmp_path / "projects")
    external = tmp_path / "external" / "seeds.gpkg"

    assert context.resolve_input_path("data/seeds/seeds.gpkg") == (
        context.layout.seeds_dir / "seeds.gpkg"
    )
    assert context.resolve_input_path(external) == external.resolve()
    assert context.portable_input_path(external) == str(external.resolve())
    assert context.resolve_input_path("repository://res/data/gpkg") == (
        REPOSITORY_ROOT / "res" / "data" / "gpkg"
    ).resolve()
    assert context.portable_input_path(REPOSITORY_ROOT / "res" / "data") == (
        "repository://res/data"
    )
    with pytest.raises(ValueError, match="escapes repository root"):
        context.resolve_input_path("repository://../outside.gpkg")


def test_shared_cache_paths_are_limited_to_repository_sandbox(
    tmp_path: Path,
) -> None:
    """Global derivatives cannot turn into arbitrary repository outputs."""
    context = initialize_project("shared-cache", projects_root=tmp_path / "projects")

    assert context.resolve_shared_cache_path(
        "repository://sandbox/imagery-cache"
    ) == (REPOSITORY_ROOT / "sandbox" / "imagery-cache").resolve()
    assert context.resolve_shared_cache_path("sandbox/cache") == (
        context.root / "sandbox" / "cache"
    ).resolve()
    with pytest.raises(ValueError, match="repository://sandbox"):
        context.resolve_shared_cache_path("repository://res/imagery-cache")


def test_loading_rejects_an_escaping_pipeline_input(tmp_path: Path) -> None:
    """Isolation applies to paths nested in pipeline configuration too."""
    context = initialize_project("nested-path", projects_root=tmp_path / "projects")
    config = yaml.safe_load(context.layout.config_path.read_text(encoding="utf-8"))
    config["pipeline"]["source"]["path"] = "../outside.gpkg"
    context.layout.config_path.write_text(
        yaml.safe_dump(config, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="escapes project root"):
        ProjectContext.load("nested-path", projects_root=tmp_path / "projects")


def test_loading_allows_explicit_external_inputs_but_not_outputs(
    tmp_path: Path,
) -> None:
    """Only source datasets and local imagery may live outside the project."""
    context = initialize_project("external-input", projects_root=tmp_path / "projects")
    config = yaml.safe_load(context.layout.config_path.read_text(encoding="utf-8"))
    config["pipeline"]["source"]["path"] = str(tmp_path / "seeds.gpkg")
    config["pipeline"]["imagery"]["sources"][0]["folders"] = [
        str(tmp_path / "orthophotos")
    ]
    context.layout.config_path.write_text(
        yaml.safe_dump(config, sort_keys=False),
        encoding="utf-8",
    )

    loaded = ProjectContext.load(
        "external-input",
        projects_root=tmp_path / "projects",
    )
    assert loaded.resolve_input_path(loaded.pipeline_config["source"]["path"]) == (
        tmp_path / "seeds.gpkg"
    ).resolve()

    config["paths"]["output_dir"] = str(tmp_path / "external-runs")
    context.layout.config_path.write_text(
        yaml.safe_dump(config, sort_keys=False),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must be relative"):
        ProjectContext.load(
            "external-input",
            projects_root=tmp_path / "projects",
        )


def test_model_comparison_output_is_a_managed_project_path(tmp_path: Path) -> None:
    """Secondary orchestration cannot redirect generated files externally."""
    context = initialize_project("comparison-path", projects_root=tmp_path / "projects")
    config = yaml.safe_load(context.layout.config_path.read_text(encoding="utf-8"))
    config["pipeline"]["model_comparison"] = {
        "output_dir": str(tmp_path / "external-comparison")
    }
    context.layout.config_path.write_text(
        yaml.safe_dump(config, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="must be relative"):
        ProjectContext.load(
            "comparison-path",
            projects_root=tmp_path / "projects",
        )


def test_project_yaml_paths_are_relative_to_the_project(tmp_path: Path) -> None:
    """Loading a scaffold must not rebase paths against the repository."""
    created = initialize_project("portable", projects_root=tmp_path / "projects")
    loaded = ProjectContext.load("portable", projects_root=tmp_path / "projects")

    assert loaded.configured_path("cache_dir") == created.root / "sandbox" / "cache"
    assert loaded.configured_path("model_cache_dir") == (
        REPOSITORY_ROOT / "sandbox" / "models"
    ).resolve()
    assert loaded.configured_path("output_dir") == created.root / "dist"
    assert loaded.configured_path("test_output_dir") == (
        created.root / "sandbox" / "tests"
    )
    assert loaded.resolve_input_path(loaded.pipeline_config["source"]["path"]) == (
        created.root / "data" / "seeds" / "seeds.gpkg"
    )
    assert loaded.relative_path(created.root / "dist" / "one") == "dist/one"


def test_deep_merge_replaces_lists_without_mutating_inputs() -> None:
    """Test overrides recurse through mappings but replace selection lists."""
    base = {
        "pipeline": {"imagery": {"provider": "base", "year": 2024}},
        "selection": {"source_fids": [1, 2]},
    }
    overrides = {
        "pipeline": {"imagery": {"provider": "test"}},
        "selection": {"source_fids": [9]},
    }

    merged = deep_merge(base, overrides)

    assert merged["pipeline"]["imagery"] == {
        "provider": "test",
        "year": 2024,
    }
    assert merged["selection"]["source_fids"] == [9]
    assert base["pipeline"]["imagery"]["provider"] == "base"


def test_run_spec_normalizes_repeated_selection() -> None:
    """A run has stable, deduplicated source and model selection."""
    spec = RunSpec(
        run_id="trial-1",
        count=3,
        source_fids=(7, 7, 9),
        model_names=("solarseg", "solarseg", "owlv2"),
        operators=("  first reviewer  ", "second reviewer"),
    )

    assert spec.source_fids == (7, 9)
    assert spec.model_names == ("solarseg", "owlv2")
    assert spec.operators == ("first reviewer", "second reviewer")
    with pytest.raises(ValueError, match="simple directory"):
        RunSpec(run_id="../trial")
    with pytest.raises(ValueError, match="Duplicate"):
        RunSpec(operators=("reviewer", " reviewer "))
    with pytest.raises(ValueError, match="non-empty"):
        RunSpec(operators=("",))


def test_run_spec_reads_legacy_operator_but_prefers_canonical_operators() -> None:
    """Persisted scalar identities become one-element canonical run tuples."""
    base = {"project": {"slug": "operators"}, "pipeline": {}, "selection": {}}

    legacy = RunSpec.from_config({**base, "run": {"operator": " reviewer "}})
    canonical = RunSpec.from_config(
        {**base, "run": {"operator": "old", "operators": ["one", "two"]}}
    )

    assert legacy.operators == ("reviewer",)
    assert canonical.operators == ("one", "two")


def test_run_spec_normalizes_structured_source_filters() -> None:
    """New operators are canonical while legacy scalar equality remains valid."""
    spec = RunSpec(
        source_filters=(
            (" active ", {"operator": "=", "value": True}),
            ("score", {"operator": ">=", "value": 0.8}),
            ("municipality", "Vila-seca"),
        )
    )

    assert dict(spec.source_filters) == {
        "active": {"operator": "eq", "value": True},
        "score": {"operator": "gte", "value": 0.8},
        "municipality": "Vila-seca",
    }
    with pytest.raises(ValueError, match="finite number"):
        RunSpec(
            source_filters=(("active", {"operator": ">", "value": True}),)
        )


def test_run_spec_normalizes_stratified_selection() -> None:
    """Stratification is a finite balanced variant of seeded random selection."""
    spec = RunSpec.from_config(
        {
            "project": {"slug": "stratified"},
            "pipeline": {"models": []},
            "selection": {
                "count": 30,
                "strategy": "random",
                "random_seed": 4,
                "stratify_by": " municipality ",
            },
            "run": {},
        }
    )

    assert spec.stratify_by == "municipality"
    with pytest.raises(ValueError, match="requires the random strategy"):
        RunSpec(count=5, selection_strategy="maximin", stratify_by="municipality")
    with pytest.raises(ValueError, match="requires a finite count"):
        RunSpec(selection_strategy="random", stratify_by="municipality")
    with pytest.raises(ValueError, match="explicit source FIDs"):
        RunSpec(
            count=5,
            source_fids=(1,),
            selection_strategy="random",
            stratify_by="municipality",
        )


def test_run_spec_clears_inapplicable_inherited_stratification() -> None:
    """All-sample, explicit-FID, and non-random overrides are not stratified."""
    config = {
        "project": {"slug": "stratified"},
        "pipeline": {"models": []},
        "selection": {
            "count": 30,
            "strategy": "random",
            "stratify_by": "municipality",
            "source_fids": [],
        },
        "run": {},
    }

    assert RunSpec.from_config(config, all_samples=True).stratify_by is None
    assert RunSpec.from_config(config, source_fids=[4]).stratify_by is None
    assert RunSpec.from_config(
        config,
        selection_strategy="source_order",
    ).stratify_by is None


def test_scaffold_supports_local_and_wms_placeholders_and_smoke_test(
    tmp_path: Path,
) -> None:
    """Both imagery modes produce a portable project and test.yaml."""
    local = initialize_project(
        "local-project",
        projects_root=tmp_path / "projects",
        imagery_source="geotiff_collection",
    )
    wms = initialize_project(
        "wms-project",
        projects_root=tmp_path / "projects",
        imagery_source="wms",
    )

    local_imagery = local.pipeline_config["imagery"]
    wms_imagery = wms.pipeline_config["imagery"]
    smoke = yaml.safe_load(local.layout.test_config_path.read_text(encoding="utf-8"))
    assert local_imagery["source"] == "project-imagery"
    assert local_imagery["sources"][0]["folders"] == ["data/orthophotos"]
    assert local_imagery["sources"][0]["catalog_path"] == (
        "sandbox/cache/imagery-index.sqlite"
    )
    assert wms_imagery["source"] == "project-wms"
    assert wms_imagery["sources"][0]["service_url"] == (
        "https://example.invalid/wms"
    )
    assert local.pipeline_config["buildings"]["enabled"] is False
    assert local.pipeline_config["parcels"]["enabled"] is False
    assert local.pipeline_config["parcels"]["cache_dir"] == (
        "sandbox/parcel-cache"
    )
    assert local.pipeline_config["consolidation"]["duplicates"]["scope"] == (
        "global"
    )
    assert local.pipeline_config["segmentation"]["quality"] == {
        "minimum_prompt_overlap": 0.75,
        "maximum_mask_to_prompt_area_ratio": 1.25,
    }
    assert smoke["schema_version"] == 1
    assert smoke["test"]["id"] == "smoke"
    assert smoke["selection"]["count"] == 1
    assert smoke["run"]["prepare_only"] is True
    assert smoke["run"]["overwrite"] is False
    assert local.layout.test_config_path == (
        local.root / "tests" / "smoke" / "test.yaml"
    )
    assert local.layout.seeds_dir.is_dir()
    assert local.layout.orthophotos_dir.is_dir()
    assert local.layout.sandbox_dir.is_dir()
    assert local.layout.test_runs_dir.is_dir()
    assert local.layout.dist_dir.is_dir()
    assert local.layout.cache_dir.is_dir()
    assert local.layout.readme_path.is_file()
    assert local.config["run"]["operators"] == []
    assert local.layout.gitignore_path.is_file()
    assert "tests/smoke/test.yaml" in local.layout.readme_path.read_text(
        encoding="utf-8"
    )
    assert list_projects(tmp_path / "projects") == ["local-project", "wms-project"]


def test_initialize_never_overwrites_an_existing_project(tmp_path: Path) -> None:
    """Repeated project initialization cannot destroy user configuration."""
    context = initialize_project("existing", projects_root=tmp_path / "projects")
    original = context.layout.config_path.read_text(encoding="utf-8")

    with pytest.raises(FileExistsError, match="already exists"):
        initialize_project(
            "existing",
            projects_root=tmp_path / "projects",
            imagery_source="wms",
        )
    assert context.layout.config_path.read_text(encoding="utf-8") == original


@pytest.mark.parametrize('region', [
    {}, [], {'bbox':[0,0,1,1]}, {'crs':'EPSG:25831'},
    {'crs':'EPSG:999999','bbox':[0,0,1,1]}, {'crs':'EPSG:25831','bbox':[0,0,0,1]},
    {'crs':'EPSG:25831','bbox':[1,1,0,0]}, {'crs':'EPSG:25831','bbox':[True,0,2,2]},
    {'crs':'EPSG:25831','bbox':[0,0,float('nan'),2]}, {'crs':'EPSG:4326','bbox':[0,90,1,91]},
])
def test_invalid_region_never_becomes_an_unrestricted_run(region: object) -> None:
    """Reject incomplete, reversed, non-finite or ambiguous plan regions."""
    with pytest.raises(ValueError):
        RunSpec.from_config({'selection': {'region': region}})
