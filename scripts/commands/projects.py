"""Project creation, plans, execution, portability and model comparisons."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from .common import PROJECT_ROOT, _show_project_result, _source_filters


@click.group("project")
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
    except (FileExistsError, FileNotFoundError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Deleted project '{slug}'")


@project_group.command("export")
@click.argument("slug")
@click.option('--exported-by', help='Name to record in the transfer manifest.')
@click.option('--mode', type=click.Choice(['reference','full','linked','area']), default='full', show_default=True)
@click.option('--estimate', is_flag=True, help='Report uncompressed input bytes; do not write an archive.')
@click.option('--web-config', type=click.Path(exists=True, path_type=Path), help='Named input roots and transfer size limit.')
@click.option("--output", required=True, type=click.Path(path_type=Path))
@click.option("--projects-root", type=click.Path(path_type=Path),
              default=PROJECT_ROOT / "projects", show_default=True)
def project_export(slug: str, output: Path, projects_root: Path, exported_by: str | None,
                   mode: str, estimate: bool, web_config: Path | None) -> None:
    """Save a project with packaged inputs or verified references to named roots."""
    import json
    from salabret_pipeline.transfer import export_project, plan_project_archive
    from salabret_web.config import load_web_config

    context = _project_context(slug, projects_root)
    try:
        config = load_web_config(web_config) if web_config else None
        roots = {r.root_id:r.path for r in config.input_roots} if config else None
        if estimate:
            click.echo(json.dumps(plan_project_archive(context, mode=mode, named_roots=roots).summary(), indent=2))
            return
        result = export_project(context, output, exported_by=exported_by, mode=mode, named_roots=roots,
                                max_bytes=config.project_transfer_max_bytes if config else None)
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Exported project '{slug}' to {result}")


@project_group.command('verify-inputs')
@click.argument('slug')
@click.option('--calada', default='inicial', show_default=True)
@click.option('--projects-root', type=click.Path(path_type=Path), default=PROJECT_ROOT / 'projects')
def verify_project_inputs(slug: str, calada: str, projects_root: Path) -> None:
    """Verify input identities and replay recorded RGB/mask windows without inference."""
    import json
    from salabret_pipeline.imagery.receipts import verify_inputs
    from salabret_pipeline.project import ProjectContext
    try:
        result = verify_inputs(ProjectContext.load(slug, projects_root=projects_root, calada_id=calada))
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@project_group.command("import")
@click.argument("archive", type=click.Path(exists=True, path_type=Path))
@click.option('--web-config', type=click.Path(exists=True, path_type=Path), help='Named input roots for referenced imagery and vectors.')
@click.option("--projects-root", type=click.Path(path_type=Path),
              default=PROJECT_ROOT / "projects", show_default=True)
def project_import(archive: Path, projects_root: Path, web_config: Path | None) -> None:
    """Restore a complete project without overwriting an existing project."""
    from salabret_pipeline.transfer import import_project

    try:
        if web_config:
            from salabret_web.config import load_web_config
            cfg = load_web_config(web_config)
            context = import_project(archive, projects_root, max_bytes=cfg.project_transfer_max_bytes,
                                     named_roots={r.root_id:r.path for r in cfg.input_roots})
        else:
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
@click.option('--calada', default='inicial', show_default=True, help='Saved production plan within this project.')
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
    calada: str,
    operators: tuple[str, ...],
    projects_root: Path,
) -> None:
    """Execute the project's editable configuration once."""
    import os
    from salabret_pipeline.project import ProjectContext, RunSpec
    from salabret_pipeline.project_test import run_project

    try:
        context = ProjectContext.load(slug, projects_root=projects_root, calada_id=calada)
        spec = RunSpec.from_config(
            context.config,
            operators=operators if operators else None,
        )
        if os.environ.get('SALABRET_JOB_ID') and os.environ.get('SALABRET_JOB_DB'):
            from salabret_web.jobs import JobStore

            store = JobStore(Path(os.environ['SALABRET_JOB_DB']))
            job_id = os.environ['SALABRET_JOB_ID']

            def progress(stage: str, completed: int, total: int, message: str) -> None:
                store.report(job_id, stage, completed, total, message)

            result = run_project(context, spec, progress=progress)
        else:
            result = run_project(context, spec)
    except (FileExistsError, FileNotFoundError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Project run completed: {slug}")
    _show_project_result(result)


@project_group.command('new-calada')
@click.argument('slug')
@click.argument('calada_id')
@click.option('--name', required=True)
@click.option('--from-calada', default='inicial')
@click.option('--projects-root', type=click.Path(path_type=Path), default=PROJECT_ROOT / 'projects')
def project_new_calada(slug: str, calada_id: str, name: str, from_calada: str, projects_root: Path) -> None:
    """Create a new editable production plan in an existing project."""
    from salabret_pipeline.calades import new_calada
    from salabret_pipeline.project import ProjectContext

    try:
        source = ProjectContext.load(slug, projects_root=projects_root, calada_id=from_calada)
        click.echo(new_calada(source, calada_id, name).layout.config_path)
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error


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
