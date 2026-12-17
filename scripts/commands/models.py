"""Model manifests, implementation status and local weight inspection."""

from __future__ import annotations

from pathlib import Path

import click
import yaml

from .common import PROJECT_ROOT


@click.group("models")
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


@models_group.command('weights')
@click.option('--cache-dir', type=click.Path(path_type=Path), default=PROJECT_ROOT / 'sandbox/models', show_default=True)
@click.option('--verify', is_flag=True, help='Check SHA-256 where the model declares a digest.')
@click.option('--json', 'as_json', is_flag=True)
def models_weights(cache_dir: Path, verify: bool, as_json: bool) -> None:
    """List cached weight files at their configured revision, without downloading or loading models."""
    import json
    from salabret_pipeline.model_catalog import list_model_manifests
    from salabret_pipeline.weight_inventory import weight_status

    rows = [weight_status(cache_dir, m, verify=verify) for m in list_model_manifests()]
    if as_json:
        click.echo(json.dumps(rows, indent=2))
    else:
        click.echo(f'Weight files in {cache_dir}:')
        for r in rows:
            suffix = ' · SHA-256 OK' if r['sha256_verified'] else ''
            click.echo(f"{r['name']:16} {r['status']:18} {r['bytes']:>12,} B{suffix}")
    if any(r['status'] == 'checksum_mismatch' for r in rows):
        raise click.ClickException('A cached weight file does not match the model manifest.')
