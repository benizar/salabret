"""Repository smoke runs and model comparisons."""

from __future__ import annotations

from pathlib import Path

import click

from .common import _show_project_result


@click.group("test")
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
@click.option('--require-masks', is_flag=True, help='Fail this smoke check if inference failed or produced no mask parts.')
def repository_test_run(
    test_config: Path,
    device: str | None,
    overwrite: bool | None,
    run_id: str | None,
    require_masks: bool,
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
    if require_masks:
        models = result['model_metadata']
        for name, row in models.items():
            click.echo(f"  {name}: {row['status']} · {row.get('device', '—')} · {row.get('time_s', '—')} s")
        detectors_ok = bool(models) and all(row['status'] == 'ok' for row in models.values())
        if not detectors_ok or result['segmenter_metadata']['status'] != 'ok' or result['mask_count'] < 1:
            raise click.ClickException('Mask smoke check failed; inspect run.yaml for counts and model errors.')
        if device == 'cuda' and any(row.get('device') != 'cuda' for row in models.values()):
            raise click.ClickException('Masks were produced, but the requested CUDA inference did not complete on GPU. See run.yaml.')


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
