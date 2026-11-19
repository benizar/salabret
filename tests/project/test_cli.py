"""Tests for project, consolidation, and review Click commands."""

import json
from pathlib import Path

from click.testing import CliRunner

from salabret_pipeline import model_comparison
from salabret_pipeline.project import ProjectContext, RunSpec, initialize_project
from salabret_review import GeoPackageReviewRepository, ReviewService
from scripts.cli import cli


def test_project_init_and_list_cli_scaffold_files(tmp_path: Path) -> None:
    """The CLI creates a project that immediately appears in project list."""
    projects_root = tmp_path / "projects"
    runner = CliRunner()

    initialized = runner.invoke(
        cli,
        [
            "project",
            "init",
            "cli-project",
            "--name",
            "CLI Project",
            "--imagery-source",
            "wms",
            "--projects-root",
            str(projects_root),
        ],
    )
    listed = runner.invoke(
        cli,
        ["project", "list", "--projects-root", str(projects_root)],
    )

    assert initialized.exit_code == 0, initialized.output
    assert (projects_root / "cli-project" / "project.yaml").is_file()
    assert (
        projects_root
        / "cli-project"
        / "tests"
        / "smoke"
        / "test.yaml"
    ).is_file()
    assert (projects_root / "cli-project" / "README.md").is_file()
    assert (projects_root / "cli-project" / ".gitignore").is_file()
    assert listed.exit_code == 0, listed.output
    assert listed.output.strip() == "cli-project"


def test_project_init_cli_reports_invalid_slug(tmp_path: Path) -> None:
    """Unsafe project names fail as a normal Click usage error."""
    result = CliRunner().invoke(
        cli,
        [
            "project",
            "init",
            "Not_Safe",
            "--projects-root",
            str(tmp_path / "projects"),
        ],
    )

    assert result.exit_code != 0
    assert "Project slug" in result.output


def test_project_delete_cli_removes_the_complete_project(tmp_path: Path) -> None:
    """Non-interactive deletion removes the managed directory only."""
    projects_root = tmp_path / "projects"
    context = initialize_project("delete-cli", projects_root=projects_root)
    (context.root / "dist" / "result.txt").write_text("result", encoding="utf-8")

    result = CliRunner().invoke(
        cli,
        [
            "project",
            "delete",
            "delete-cli",
            "--yes",
            "--projects-root",
            str(projects_root),
        ],
    )

    assert result.exit_code == 0, result.output
    assert not context.root.exists()


def test_project_run_uses_only_the_saved_configuration(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Real project executions cannot carry transient pipeline overrides."""
    projects_root = tmp_path / "projects"
    initialize_project("saved-run", projects_root=projects_root)
    captured: dict[str, object] = {}

    def fake_run_project(context: ProjectContext, spec: RunSpec) -> dict[str, object]:
        captured.update(context=context, spec=spec)
        return {
            "sample_count": 0,
            "detection_count": 0,
            "consensus_count": 0,
            "mask_count": 0,
            "installation_count": 0,
            "output_dir": context.layout.dist_dir,
        }

    monkeypatch.setattr(
        "salabret_pipeline.project_test.run_project",
        fake_run_project,
    )
    runner = CliRunner()
    help_result = runner.invoke(cli, ["project", "run", "--help"])
    result = runner.invoke(
        cli,
        [
            "project",
            "run",
            "saved-run",
            "--operator",
            "first reviewer",
            "--operator",
            "second reviewer",
            "--projects-root",
            str(projects_root),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "--count" not in help_result.output
    assert "--model" not in help_result.output
    assert "--overwrite" not in help_result.output
    spec = captured["spec"]
    assert isinstance(spec, RunSpec)
    assert spec.run_id == "saved-run"
    assert spec.overwrite is False
    assert spec.operators == ("first reviewer", "second reviewer")


def test_project_execution_commands_are_grouped() -> None:
    """Project execution and comparison only appear under the project group."""
    runner = CliRunner()
    root_help = runner.invoke(cli, ["--help"])
    project_help = runner.invoke(cli, ["project", "--help"])

    assert root_help.exit_code == 0
    assert "\n  compare-models " not in root_help.output
    assert "\n  project " in root_help.output
    assert project_help.exit_code == 0
    assert "compare-models" in project_help.output


def test_compare_models_cli_passes_the_selected_project(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Model comparison cannot fall back to repository-global configuration."""
    projects_root = tmp_path / "projects"
    initialize_project("compare-cli", projects_root=projects_root)
    captured: dict[str, ProjectContext] = {}

    def fake_run_model_comparison(
        context: ProjectContext,
        **_options,
    ) -> dict[str, object]:
        captured["context"] = context
        return {
            "proposal_count": 2,
            "group_count": 1,
            "output_dir": context.layout.dist_dir / "model-comparisons",
        }

    monkeypatch.setattr(
        model_comparison,
        "run_model_comparison",
        fake_run_model_comparison,
    )
    result = CliRunner().invoke(
        cli,
        [
            "project",
            "compare-models",
            "compare-cli",
            "--projects-root",
            str(projects_root),
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["context"].layout.slug == "compare-cli"


def test_repository_compare_models_uses_the_canonical_test_context(
    monkeypatch,
) -> None:
    """The small zero-shot benchmark reuses repository-test data and caches."""
    captured: dict[str, object] = {}

    def fake_run_model_comparison(
        context: ProjectContext,
        **options: object,
    ) -> dict[str, object]:
        captured.update(context=context, options=options)
        return {
            "proposal_count": 4,
            "group_count": 3,
            "output_dir": Path("sandbox/repository-tests/comparison"),
        }

    monkeypatch.setattr(
        model_comparison,
        "run_model_comparison",
        fake_run_model_comparison,
    )
    result = CliRunner().invoke(
        cli,
        [
            "test",
            "compare-models",
            "tests/repository/fifty-random/test.yaml",
            "--count",
            "10",
        ],
    )

    assert result.exit_code == 0, result.output
    context = captured["context"]
    assert isinstance(context, ProjectContext)
    assert context.config["test"]["id"] == "fifty-random"
    assert captured["options"]["models"] == (
        "owlv2",
        "groundingdino",
        "yoloworld",
    )


def test_project_run_reports_existing_outputs_as_a_cli_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Output collision protection is actionable and does not show a traceback."""
    projects_root = tmp_path / "projects"
    initialize_project("protected-run", projects_root=projects_root)

    def refuse_existing_run(*_args: object, **_kwargs: object) -> None:
        raise FileExistsError(
            "Project output already exists: full. Completed executions are "
            "immutable; duplicate the project instead."
        )

    monkeypatch.setattr(
        "salabret_pipeline.project_test.run_project",
        refuse_existing_run,
    )
    result = CliRunner().invoke(
        cli,
        [
            "project",
            "run",
            "protected-run",
            "--projects-root",
            str(projects_root),
        ],
    )

    assert result.exit_code == 1
    assert "duplicate the project instead" in result.output
    assert "Traceback" not in result.output


def _write_polygon_collection(path: Path, id_property: str) -> None:
    """Write two overlapping polygons with stable source identifiers."""
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [[0, 0], [0.001, 0], [0.001, 0.001], [0, 0]]
                            ],
                        },
                        "properties": {id_property: "candidate-a"},
                    },
                    {
                        "type": "Feature",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [0, 0],
                                    [0.001, 0],
                                    [0.001, 0.001],
                                    [0, 0],
                                ]
                            ],
                        },
                        "properties": {id_property: "candidate-b"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )


def test_masks_consolidate_cli_deduplicates_across_inputs(
    tmp_path: Path,
) -> None:
    """The standalone command consolidates masks globally across files."""
    first = tmp_path / "first.geojson"
    second = tmp_path / "second.geojson"
    output_dir = tmp_path / "consolidated"
    _write_polygon_collection(first, "mask_id")
    _write_polygon_collection(second, "mask_id")

    result = CliRunner().invoke(
        cli,
        [
            "masks",
            "consolidate",
            str(first),
            str(second),
            "--source-crs",
            "EPSG:4326",
            "--target-crs",
            "EPSG:3857",
            "--output-dir",
            str(output_dir),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Installations:        1" in result.output
    assert (output_dir / "installations.geojson").is_file()
    assert (output_dir / "installations.gpkg").is_file()


def test_review_cli_initializes_and_exports_collection(tmp_path: Path) -> None:
    """The review CLI persists imports and produces a validated export."""
    source = tmp_path / "installations.geojson"
    workspace = tmp_path / "review.gpkg"
    output = tmp_path / "reviewed.geojson"
    _write_polygon_collection(source, "installation_id")
    initialized = CliRunner().invoke(
        cli,
        [
            "review",
            "init",
            "--workspace",
            str(workspace),
            "--input",
            str(source),
            "--source-crs",
            "EPSG:4326",
            "--working-crs",
            "EPSG:3857",
        ],
    )
    exported = CliRunner().invoke(
        cli,
        [
            "review",
            "export",
            "--workspace",
            str(workspace),
            "--output",
            str(output),
        ],
    )

    assert initialized.exit_code == 0, initialized.output
    assert exported.exit_code != 0
    assert "overlap" in exported.output.lower()
    assert not output.exists()


def test_review_serve_discovers_workspaces_below_current_directory(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The review GUI starts without requiring repository-specific paths."""
    workspace = tmp_path / "copied-package" / "review.gpkg"
    workspace.parent.mkdir()
    service = ReviewService(GeoPackageReviewRepository(workspace))
    service.create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:4326",
    )
    captured: dict[str, object] = {}

    def fake_run(application, *, host: str, port: int) -> None:
        captured.update(application=application, host=host, port=port)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("uvicorn.run", fake_run)
    result = CliRunner().invoke(cli, ["review", "serve"])

    assert result.exit_code == 0, result.output
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8000
    application = captured["application"]
    assert [
        descriptor.package_name
        for descriptor in application.state.catalog.list_workspaces()
    ] == ["copied-package"]


def test_review_serve_rejects_mixed_workspace_and_root(tmp_path: Path) -> None:
    """Direct and discovery modes cannot be ambiguously combined."""
    workspace = tmp_path / "review.gpkg"
    ReviewService(GeoPackageReviewRepository(workspace)).create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:4326",
    )

    result = CliRunner().invoke(
        cli,
        [
            "review",
            "serve",
            "--workspace",
            str(workspace),
            "--root",
            str(tmp_path),
        ],
    )

    assert result.exit_code == 2
    assert "either --workspace or --root" in result.output
