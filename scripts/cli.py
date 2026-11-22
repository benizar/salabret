#!/usr/bin/env python3
"""
Salabret CLI — Seed-guided segmentation, mask review and export.

Usage:
    python -m salabret run --module langsam
    python -m salabret modules
    python -m salabret config --check
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import click
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"


def load_config() -> dict:
    """Load global configuration."""
    if not CONFIG_PATH.exists():
        click.echo(f"ERROR: Config file not found: {CONFIG_PATH}")
        sys.exit(1)
    return yaml.safe_load(open(CONFIG_PATH))


def get_modules_dir() -> Path:
    """Get modules directory path."""
    return PROJECT_ROOT / "modules"


def list_modules() -> list[str]:
    """List available modules."""
    modules_dir = get_modules_dir()
    if not modules_dir.exists():
        return []
    return [
        d.name
        for d in modules_dir.iterdir()
        if d.is_dir() and (d / "__init__.py").exists()
    ]


def load_module_config(module_name: str) -> dict:
    """Load module-specific configuration."""
    module_config_path = get_modules_dir() / module_name / "config.yaml"
    if module_config_path.exists():
        return yaml.safe_load(open(module_config_path))
    return {}


@click.group()
@click.version_option(version="0.1.0")
def cli():
    """Salabret — seed-guided geospatial segmentation."""
    pass


@cli.command()
@click.option("--module", "-m", required=True, help="Module(s) to run, comma-separated")
@click.option("--ortho", type=click.Path(exists=True), help="Orthophoto path (overrides config)")
@click.option("--tiles", type=click.Path(exists=True), help="Tiles directory or GeoJSON grid")
@click.option("--tile-id", help="Process single tile ID")
@click.option("--overwrite", is_flag=True, help="Overwrite existing outputs")
@click.option("--params", multiple=True, help="Module params as key=value")
def run(module, ortho, tiles, tile_id, overwrite, params):
    """Run one or more configured detection/segmentation modules."""
    config = load_config()
    project_root = Path(config.get("project_root", str(PROJECT_ROOT)))

    # Resolve ortho path
    ortho_path = Path(ortho) if ortho else project_root / config.get("ortho_path", "sandbox/data/ortho/")
    if not ortho_path.exists():
        click.echo(f"ERROR: Ortho path not found: {ortho_path}")
        sys.exit(1)

    # Parse extra params
    extra_params = {}
    for p in params:
        if "=" in p:
            k, v = p.split("=", 1)
            extra_params[k.strip()] = v.strip()

    # Process each module
    modules = [m.strip() for m in module.split(",")]
    for mod_name in modules:
        click.echo(f"\n{'='*60}")
        click.echo(f"Running module: {mod_name}")
        click.echo(f"{'='*60}")

        mod_config = load_module_config(mod_name)
        mod_config.update(extra_params)

        # Import and run module
        try:
            mod_path = get_modules_dir() / mod_name
            sys.path.insert(0, str(mod_path.parent))
            mod = __import__(mod_name)

            if hasattr(mod, "run_langsam"):
                mod.run_langsam(
                    ortho_path=ortho_path,
                    config=mod_config,
                    output_dir=project_root / config.get("output_path", "dist/masks") / mod_name,
                    tiles_path=Path(tiles) if tiles else None,
                    tile_id=tile_id,
                    overwrite=overwrite,
                )
            else:
                click.echo(f"WARNING: Module {mod_name} has no run_langsam function")
        except ImportError as e:
            click.echo(f"ERROR: Could not import module {mod_name}: {e}")
            sys.exit(1)
        except Exception as e:
            click.echo(f"ERROR: Module {mod_name} failed: {e}")
            sys.exit(1)


@cli.command()
def modules():
    """List available modules."""
    mods = list_modules()
    if not mods:
        click.echo("No modules found in modules/")
        return

    click.echo("Available modules:")
    for mod in mods:
        config = load_module_config(mod)
        desc = config.get("description", "No description")
        click.echo(f"  {mod:<20} — {desc}")


@cli.command()
@click.option("--check", is_flag=True, help="Validate configuration")
def config(check):
    """Show or validate configuration."""
    cfg = load_config()

    if check:
        click.echo("Checking configuration...")
        errors = []

        # Check required keys
        required = ["project_name", "ortho_path", "output_path"]
        for key in required:
            if key not in cfg:
                errors.append(f"Missing required key: {key}")

        # Check ortho path exists
        ortho_path = PROJECT_ROOT / cfg.get("ortho_path", "")
        if not ortho_path.exists():
            errors.append(f"Ortho path does not exist: {ortho_path}")

        # Check modules
        mods = list_modules()
        if not mods:
            errors.append("No modules found")

        if errors:
            click.echo("Configuration errors:")
            for e in errors:
                click.echo(f"  - {e}")
            sys.exit(1)
        else:
            click.echo("Configuration OK")
            click.echo(f"  Project: {cfg.get('project_name')}")
            click.echo(f"  Modules: {', '.join(mods)}")
    else:
        click.echo(yaml.dump(cfg, default_flow_style=False))


@cli.command()
@click.option("--masks", type=click.Path(exists=True, path_type=Path), required=True,
              help="Directory with detected mask GeoJSON files.")
@click.option("--reference", type=click.Path(exists=True, path_type=Path), required=True,
              help="Reference point dataset (GeoPackage/Shapefile with prosumer locations).")
@click.option("--buffer", type=float, default=50.0, show_default=True,
              help="Buffer distance in meters around masks.")
@click.option("--snap-tolerance", type=float, default=10.0, show_default=True,
              help="Snap tolerance for point-in-mask test (meters).")
@click.option("--tile-id", default=None, help="Process only masks for this tile ID.")
@click.option("--output", type=click.Path(path_type=Path), default=None,
              help="Output directory for analysis results.")
def analyze(masks, reference, buffer, snap_tolerance, tile_id, output):
    """Analyze proximity between detected masks and reference points."""
    sys.path.insert(0, str(PROJECT_ROOT / "modules" / "langsam"))
    from proximity import (
        load_masks,
        load_reference_points,
        analyze_proximity,
        generate_report,
        export_annotated_masks,
    )

    output_dir = output or PROJECT_ROOT / "dist" / "analysis"

    click.echo(f"Loading masks from: {masks}")
    masks_gdf = load_masks(masks, tile_id)
    if masks_gdf.empty:
        click.echo("No masks found.")
        return
    click.echo(f"  Loaded {len(masks_gdf)} masks")

    click.echo(f"Loading reference from: {reference}")
    ref_gdf = load_reference_points(reference)
    click.echo(f"  Loaded {len(ref_gdf)} reference points")

    click.echo(f"\nRunning proximity analysis (buffer={buffer}m, snap={snap_tolerance}m)...")
    results = analyze_proximity(masks_gdf, ref_gdf, buffer, snap_tolerance)

    generate_report(results, output_dir)
    export_annotated_masks(masks_gdf, ref_gdf, output_dir, buffer)


@cli.command()
@click.argument("lat", type=float)
@click.argument("lon", type=float)
@click.option("--size", type=int, default=1000, show_default=True, help="Area size in meters (square)")
@click.option("--format", "fmt", type=click.Choice(["geotiff", "jpeg", "png"]), default="geotiff",
              show_default=True, help="Output format")
@click.option("--service", type=click.Choice(["icgc", "ign"]), default=None,
              help="WMS service (auto-detect based on location)")
@click.option("--layer", default=None, help="WMS layer name (uses service default)")
@click.option("--output-dir", type=click.Path(path_type=Path), default=None,
              help="Output directory (default: sandbox/data/ortho/)")
@click.option("--output-name", default=None, help="Output filename without extension")
def fetch(lat, lon, size, fmt, service, layer, output_dir, output_name):
    """Download orthophoto from WMS service (ICGC/IGN) by coordinates."""
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    from fetch_ortho import fetch_ortho, validate_download

    out = fetch_ortho(
        center_lat=lat,
        center_lon=lon,
        size_m=size,
        output_format=fmt,
        service_key=service,
        layer=layer,
        output_dir=output_dir,
        output_name=output_name,
    )
    val = validate_download(out)
    if val["valid"]:
        click.echo(f"\nOK: {val['width']}x{val['height']} px, {val['format']}, {val['size_kb']:.0f} KB")
    else:
        click.echo(f"\nWARNING: File may be invalid: {val}")


def _show_project_result(result: dict[str, Any]) -> None:
    """Print the stable summary shared by project runs and tests."""
    click.echo(f"  Samples:    {result['sample_count']}")
    click.echo(f"  Detections: {result['detection_count']}")
    click.echo(f"  Consensus:  {result['consensus_count']}")
    click.echo(f"  Masks:      {result['mask_count']}")
    click.echo(f"  Installations: {result['installation_count']}")
    click.echo(f"  Output:     {result['output_dir']}")


def _source_filters(values: tuple[str, ...]) -> dict[str, object]:
    """Parse repeated ATTRIBUTE=VALUE filters using YAML scalar values."""
    filters: dict[str, object] = {}
    for raw_value in values:
        if "=" not in raw_value:
            raise click.BadParameter(
                "source filters must use ATTRIBUTE=VALUE",
                param_hint="--source-filter",
            )
        name, serialized = raw_value.split("=", 1)
        name = name.strip()
        value = yaml.safe_load(serialized)
        if not name or isinstance(value, (dict, list)):
            raise click.BadParameter(
                "source filters require a non-empty attribute and scalar value",
                param_hint="--source-filter",
            )
        filters[name] = value
    return filters


@cli.group("project")
def project_group() -> None:
    """Manage editable projects and their single executions."""


@project_group.command("init")
@click.argument("slug")
@click.option("--name", default=None, help="Human-readable project name.")
@click.option(
    "--imagery-source",
    type=click.Choice(["mgrs_1k_wms", "coord_1k_wms", "geotiff_collection", "wms"]),
    default="geotiff_collection",
    show_default=True,
    help="Imagery configuration placeholder to scaffold.",
)
@click.option(
    "--projects-root",
    type=click.Path(path_type=Path),
    default=PROJECT_ROOT / "projects",
    show_default=True,
)
def project_init(
    slug: str,
    name: str | None,
    imagery_source: str,
    projects_root: Path,
) -> None:
    """Create ``projects/SLUG`` with project and smoke-test YAML files."""
    from salabret_pipeline.project import initialize_project

    try:
        context = initialize_project(
            slug,
            projects_root=projects_root,
            name=name,
            imagery_source=imagery_source,
        )
    except (FileExistsError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Initialized project '{context.layout.slug}' at {context.root}")


@project_group.command("list")
@click.option(
    "--projects-root",
    type=click.Path(path_type=Path),
    default=PROJECT_ROOT / "projects",
    show_default=True,
)
def project_list(projects_root: Path) -> None:
    """List persistent projects with a project.yaml file."""
    from salabret_pipeline.project import list_projects

    projects = list_projects(projects_root)
    if not projects:
        click.echo("No projects found.")
        return
    for slug in projects:
        click.echo(slug)


@project_group.command("delete")
@click.argument("slug")
@click.option("--yes", is_flag=True, help="Delete without an interactive prompt.")
@click.option(
    "--projects-root",
    type=click.Path(path_type=Path),
    default=PROJECT_ROOT / "projects",
    show_default=True,
)
def project_delete(slug: str, yes: bool, projects_root: Path) -> None:
    """Delete an entire managed project directory."""
    from salabret_web.projects import delete_project

    if not yes and not click.confirm(
        f"Delete projects/{slug} and all of its managed data?",
        default=False,
    ):
        raise click.Abort()
    try:
        delete_project(projects_root, slug)
    except (FileNotFoundError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Deleted project '{slug}'")


@project_group.command("export")
@click.argument("slug")
@click.option("--output", required=True, type=click.Path(path_type=Path))
@click.option("--projects-root", type=click.Path(path_type=Path),
              default=PROJECT_ROOT / "projects", show_default=True)
def project_export(slug: str, output: Path, projects_root: Path) -> None:
    """Save a complete project, its data, caches and review decisions to ZIP."""
    from salabret_pipeline.transfer import export_project

    context = _project_context(slug, projects_root)
    try:
        result = export_project(context, output)
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Exported project '{slug}' to {result}")


@project_group.command("import")
@click.argument("archive", type=click.Path(exists=True, path_type=Path))
@click.option("--projects-root", type=click.Path(path_type=Path),
              default=PROJECT_ROOT / "projects", show_default=True)
def project_import(archive: Path, projects_root: Path) -> None:
    """Restore a complete project without overwriting an existing project."""
    from salabret_pipeline.transfer import import_project

    try:
        context = import_project(archive, projects_root)
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Imported project '{context.layout.slug}' at {context.root}")


def _project_context(slug: str, projects_root: Path) -> Any:
    """Load a CLI project and convert configuration errors to Click errors."""
    from salabret_pipeline.project import ProjectContext

    try:
        return ProjectContext.load(slug, projects_root=projects_root)
    except (FileNotFoundError, ValueError) as error:
        raise click.ClickException(str(error)) from error


@project_group.command("run")
@click.argument("slug")
@click.option(
    "--operator",
    "operators",
    multiple=True,
    help="Operator recorded in run metadata; repeat for every operator.",
)
@click.option(
    "--projects-root",
    type=click.Path(path_type=Path),
    default=PROJECT_ROOT / "projects",
    show_default=True,
)
def project_run(
    slug: str,
    operators: tuple[str, ...],
    projects_root: Path,
) -> None:
    """Execute the project's editable configuration once."""
    from salabret_pipeline.project import RunSpec
    from salabret_pipeline.project_test import run_project

    context = _project_context(slug, projects_root)
    try:
        spec = RunSpec.from_config(
            context.config,
            operators=operators if operators else None,
        )
        result = run_project(context, spec)
    except (FileExistsError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Project run completed: {slug}")
    _show_project_result(result)


@project_group.command("test")
@click.argument("slug")
@click.option(
    "--test-config",
    type=click.Path(path_type=Path),
    default=Path("tests/smoke/test.yaml"),
    show_default=True,
)
@click.option("--count", type=click.IntRange(min=1), default=None)
@click.option("--source-fid", type=int, multiple=True)
@click.option("--source-filter", multiple=True, metavar="ATTRIBUTE=VALUE")
@click.option(
    "--selection-strategy",
    type=click.Choice(["source_order", "maximin", "random"]),
    default=None,
)
@click.option("--random-seed", type=int, default=None)
@click.option("--model", "models", multiple=True)
@click.option("--device", type=click.Choice(["auto", "cuda", "cpu"]), default=None)
@click.option("--prepare-only/--no-prepare-only", default=None)
@click.option("--overwrite/--no-overwrite", default=None)
@click.option("--run-id", default=None)
@click.option(
    "--projects-root",
    type=click.Path(path_type=Path),
    default=PROJECT_ROOT / "projects",
    show_default=True,
)
def project_test(
    slug: str,
    test_config: Path,
    count: int | None,
    source_fid: tuple[int, ...],
    source_filter: tuple[str, ...],
    selection_strategy: str | None,
    random_seed: int | None,
    models: tuple[str, ...],
    device: str | None,
    prepare_only: bool | None,
    overwrite: bool | None,
    run_id: str | None,
    projects_root: Path,
) -> None:
    """Run test.yaml overrides and selection through the project engine."""
    from salabret_pipeline.project_test import run_project_test

    context = _project_context(slug, projects_root)
    try:
        result = run_project_test(
            context,
            test_config,
            run_id=run_id,
            count=count,
            source_fids=source_fid or None,
            source_filters=(
                _source_filters(source_filter) if source_filter else None
            ),
            selection_strategy=selection_strategy,
            random_seed=random_seed,
            model_names=models or None,
            device=device,
            prepare_only=prepare_only,
            overwrite=overwrite,
        )
    except (FileExistsError, FileNotFoundError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Project test completed: {slug}")
    _show_project_result(result)


@cli.group("test")
def test_group() -> None:
    """Run self-contained repository-level pipeline tests."""


@test_group.command("run")
@click.argument(
    "test_config",
    type=click.Path(path_type=Path),
    default=Path("tests/repository/fifty-random/test.yaml"),
)
@click.option("--device", type=click.Choice(["auto", "cuda", "cpu"]), default=None)
@click.option("--overwrite/--no-overwrite", default=None)
@click.option("--run-id", default=None)
def repository_test_run(
    test_config: Path,
    device: str | None,
    overwrite: bool | None,
    run_id: str | None,
) -> None:
    """Run one repository test through the canonical project engine."""
    from salabret_pipeline.project_test import run_repository_test

    try:
        result = run_repository_test(
            test_config,
            device=device,
            overwrite=overwrite,
            run_id=run_id,
        )
    except (FileExistsError, FileNotFoundError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Repository test completed: {test_config}")
    _show_project_result(result)


@test_group.command("compare-models")
@click.argument(
    "test_config",
    type=click.Path(path_type=Path),
    default=Path("tests/repository/fifty-random/test.yaml"),
)
@click.option(
    "--count",
    type=click.IntRange(min=1),
    default=10,
    show_default=True,
    help="Number of reproducibly selected cases to compare.",
)
@click.option(
    "--source-fid",
    type=int,
    multiple=True,
    help="Use explicit source FID(s); repeat the option.",
)
@click.option(
    "--model",
    "models",
    type=str,
    multiple=True,
    help="Registered model(s); defaults to the repository test configuration.",
)
@click.option(
    "--device",
    type=click.Choice(["auto", "cuda", "cpu"]),
    default="auto",
    show_default=True,
)
@click.option("--run-id", default="zero-shot-10", show_default=True)
def repository_compare_models(
    test_config: Path,
    count: int,
    source_fid: tuple[int, ...],
    models: tuple[str, ...],
    device: str,
    run_id: str,
) -> None:
    """Compare configured models using one repository-test selection."""
    from salabret_pipeline.model_comparison import run_model_comparison
    from salabret_pipeline.project_test import load_repository_test

    try:
        context, _spec = load_repository_test(test_config)
        result = run_model_comparison(
            context,
            count=count,
            source_fids=source_fid or None,
            models=models or None,
            device=device,
            run_id=run_id,
        )
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Repository model comparison completed: {test_config}")
    click.echo(f"  Proposals: {result['proposal_count']}")
    click.echo(f"  Accepted candidates: {result['group_count']}")
    click.echo(f"  Output:    {result['output_dir']}")


@project_group.command("compare-models")
@click.argument("slug")
@click.option("--count", type=click.IntRange(min=1), default=5, show_default=True,
              help="Number of selected cases to compare.")
@click.option("--source-fid", type=int, multiple=True,
              help="Use explicit source FID(s); repeat the option.")
@click.option("--model", "models",
              type=str, multiple=True,
              help="Registered model(s); defaults to project comparison settings.")
@click.option("--device", type=click.Choice(["auto", "cuda", "cpu"]), default="auto",
              show_default=True)
@click.option("--run-id", default="comparison", show_default=True)
@click.option(
    "--projects-root",
    type=click.Path(path_type=Path),
    default=PROJECT_ROOT / "projects",
    show_default=True,
)
def project_compare_models(
    slug: str,
    count: int,
    source_fid: tuple[int, ...],
    models: tuple[str, ...],
    device: str,
    run_id: str,
    projects_root: Path,
) -> None:
    """Compare additional configured models within a project."""
    from salabret_pipeline.model_comparison import run_model_comparison

    context = _project_context(slug, projects_root)
    try:
        result = run_model_comparison(
            context,
            count=count,
            source_fids=source_fid or None,
            models=models or None,
            device=device,
            run_id=run_id,
        )
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Project model comparison completed: {slug}")
    click.echo(f"  Proposals: {result['proposal_count']}")
    click.echo(f"  Accepted candidates: {result['group_count']}")
    click.echo(f"  Output:    {result['output_dir']}")


@cli.group("models")
def models_group() -> None:
    """Inspect model provenance, downloads and implementation status."""


@models_group.command("list")
def models_list() -> None:
    """List every model manifest, including planned evaluation candidates."""
    from salabret_pipeline.model_catalog import list_model_manifests

    for record in list_model_manifests():
        click.echo(f"{record['name']}\t{record['type']}\t{record['status']}\t{record['model_name']}")


@models_group.command("show")
@click.argument("name")
def models_show(name: str) -> None:
    """Print one model's origin, artifact, resources and adapter metadata."""
    from salabret_pipeline.model_catalog import model_manifest

    try:
        record = model_manifest(name)
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(yaml.safe_dump(record, sort_keys=False, allow_unicode=True))


@cli.group("masks")
def masks_group() -> None:
    """Normalize and consolidate mask datasets."""


@masks_group.command("consolidate")
@click.argument(
    "inputs",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, path_type=Path),
)
@click.option("--target-crs", required=True, help="Metric working CRS.")
@click.option("--source-crs", default=None, help="Override input GeoJSON CRS.")
@click.option("--layer", default=None, help="GeoPackage input layer.")
@click.option("--id-property", default="mask_id", show_default=True)
@click.option("--seed-property", default="sample_id", show_default=True)
@click.option("--score-property", default=None)
@click.option("--iou-threshold", type=float, default=0.50, show_default=True)
@click.option("--iom-threshold", type=float, default=0.80, show_default=True)
@click.option("--max-area-ratio", type=float, default=4.0, show_default=True)
@click.option("--max-gap", type=float, default=2.0, show_default=True)
@click.option(
    "--output-dir",
    required=True,
    type=click.Path(path_type=Path),
)
def consolidate_masks(
    inputs: tuple[Path, ...],
    target_crs: str,
    source_crs: str | None,
    layer: str | None,
    id_property: str,
    seed_property: str,
    score_property: str | None,
    iou_threshold: float,
    iom_threshold: float,
    max_area_ratio: float,
    max_gap: float,
    output_dir: Path,
) -> None:
    """Deduplicate masks globally and group installation candidates."""
    from salabret_masks import (
        DuplicateConfig,
        deduplicate_masks,
        group_installations,
        load_many_masks,
        write_geojson,
        write_geopackage,
    )

    configured_inputs = []
    for index, path in enumerate(inputs, start=1):
        options: dict[str, Any] = {
            "source_name": f"{path.stem}-{index}",
            "id_property": id_property,
            "seed_property": seed_property,
            "score_property": score_property,
        }
        if source_crs is not None:
            options["source_crs"] = source_crs
        if layer is not None:
            options["layer"] = layer
        configured_inputs.append((path, options))
    try:
        records = load_many_masks(configured_inputs, target_crs=target_crs)
        deduplicated = deduplicate_masks(
            records,
            config=DuplicateConfig(
                iou_threshold=iou_threshold,
                iom_threshold=iom_threshold,
                max_area_ratio=max_area_ratio,
            ),
        )
        installations = group_installations(deduplicated, max_gap=max_gap)
        output_dir.mkdir(parents=True, exist_ok=True)
        write_geojson(
            installations,
            output_dir / "installations.geojson",
        )
        if installations:
            write_geopackage(
                installations,
                output_dir / "installations.gpkg",
                layer="installations",
            )
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Input masks:          {len(records)}")
    click.echo(f"Deduplicated masks:   {len(deduplicated)}")
    click.echo(f"Installations:        {len(installations)}")
    click.echo(f"Output:               {output_dir}")


@cli.group("web")
def web_group() -> None:
    """Serve the unified segmentation, review, and analysis workbench."""


@web_group.command("serve")
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=PROJECT_ROOT / "salabret-web.yaml",
    show_default=True,
    help="Workbench server, storage, and worker configuration.",
)
def web_serve(config_path: Path) -> None:
    """Serve the workbench using one explicit YAML configuration."""
    try:
        import uvicorn

        from salabret_web import create_web_app, load_web_config
    except ImportError as error:
        raise click.ClickException(
            "Web dependencies are not installed"
        ) from error
    try:
        web_config = load_web_config(config_path)
        application = create_web_app(web_config)
    except (FileNotFoundError, OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    uvicorn.run(application, host=web_config.host, port=web_config.port)


@cli.group("review")
def review_group() -> None:
    """Initialize, serve, and export mask review collections."""


@review_group.command("init")
@click.option("--workspace", required=True, type=click.Path(path_type=Path))
@click.option(
    "--input",
    "input_path",
    required=True,
    type=click.Path(exists=True, path_type=Path),
)
@click.option("--collection-id", default="review", show_default=True)
@click.option("--name", default="Mask review", show_default=True)
@click.option("--working-crs", required=True)
@click.option("--source-crs", default=None)
@click.option("--layer", default="installations", show_default=True)
@click.option("--id-property", default="installation_id", show_default=True)
@click.option("--wms-url", default=None)
@click.option("--wms-layer", default=None)
def review_init(
    workspace: Path,
    input_path: Path,
    collection_id: str,
    name: str,
    working_crs: str,
    source_crs: str | None,
    layer: str,
    id_property: str,
    wms_url: str | None,
    wms_layer: str | None,
) -> None:
    """Create a review GeoPackage while preserving source evidence layers."""
    from salabret_review import (
        GeoPackageReviewRepository,
        ImportItem,
        ReviewService,
        prepare_review_workspace,
    )

    try:
        records = prepare_review_workspace(
            input_path,
            workspace,
            working_crs=working_crs,
            source_crs=source_crs,
            layer=layer,
            id_property=id_property,
        )
        service = ReviewService(GeoPackageReviewRepository(workspace))
        wms = (
            {"url": wms_url, "layers": wms_layer}
            if wms_url and wms_layer
            else {}
        )
        service.create_collection(
            name,
            collection_id=collection_id,
            working_crs=working_crs,
            wms=wms,
        )
        service.import_items(
            collection_id,
            [
                ImportItem(
                    item_id=record.source_feature_id,
                    geometry=record.geometry,
                    properties=record.properties,
                    source_id=record.record_id,
                )
                for record in records
            ],
            source_crs=working_crs,
        )
    except (FileExistsError, OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Review collection: {collection_id}")
    click.echo(f"Items:             {len(records)}")
    click.echo(f"Workspace:         {workspace}")


@review_group.command("serve")
@click.option(
    "--workspace",
    required=False,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--root",
    "roots",
    multiple=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Directory to scan recursively for portable review GeoPackages.",
)
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", type=click.IntRange(1, 65535), default=8000, show_default=True)
def review_serve(
    workspace: Path | None,
    roots: tuple[Path, ...],
    host: str,
    port: int,
) -> None:
    """Serve one workspace or discover portable packages below directories."""
    if workspace is not None and roots:
        raise click.UsageError("Use either --workspace or --root, not both")
    try:
        import uvicorn

        from salabret_review import create_app, create_catalog_app
    except ImportError as error:
        raise click.ClickException(
            "Review web dependencies are not installed"
        ) from error
    try:
        application = (
            create_app(workspace)
            if workspace is not None
            else create_catalog_app(roots or (Path.cwd(),))
        )
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    uvicorn.run(application, host=host, port=port)


@review_group.command("export")
@click.option(
    "--workspace",
    required=True,
    type=click.Path(exists=True, path_type=Path),
)
@click.option("--collection-id", default=None)
@click.option("--output", required=True, type=click.Path(path_type=Path))
@click.option("--reviewed-only", is_flag=True)
@click.option("--overlap-tolerance", type=float, default=0.0, show_default=True)
def review_export(
    workspace: Path,
    collection_id: str | None,
    output: Path,
    reviewed_only: bool,
    overlap_tolerance: float,
) -> None:
    """Export active reviewed geometry after topology validation."""
    from salabret_review import GeoPackageReviewRepository, ReviewService

    repository = GeoPackageReviewRepository(workspace)
    service = ReviewService(repository)
    try:
        selected_collection_id = collection_id
        if selected_collection_id is None:
            mask_collections = [
                item
                for item in repository.list_collections()
                if item.purpose == "mask_output"
            ]
            if len(mask_collections) != 1:
                raise ValueError(
                    "--collection-id is required unless the workspace has "
                    "exactly one mask output collection"
                )
            selected_collection_id = mask_collections[0].collection_id
        if output.suffix.lower() == ".gpkg":
            service.export_geopackage(
                selected_collection_id,
                output,
                reviewed_only=reviewed_only,
                overlap_area_tolerance=overlap_tolerance,
            )
        elif output.suffix.lower() in {".geojson", ".json"}:
            service.export_geojson(
                selected_collection_id,
                output,
                reviewed_only=reviewed_only,
                overlap_area_tolerance=overlap_tolerance,
            )
        else:
            raise ValueError("Review output must be .geojson or .gpkg")
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Exported: {output}")


if __name__ == "__main__":
    cli()
