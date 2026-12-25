"""Serve the workbench, manage review workspaces and export reviewed geometries."""

from __future__ import annotations

from pathlib import Path

import click

from .common import PROJECT_ROOT


@click.group("web")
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


@click.group("review")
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
@click.option("--pilot-access", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--pilot-socket", type=click.Path(dir_okay=False, path_type=Path))
def review_serve(
    workspace: Path | None,
    roots: tuple[Path, ...],
    host: str,
    port: int,
    pilot_access: Path | None,
    pilot_socket: Path | None,
) -> None:
    """Serve one workspace or discover portable packages below directories."""
    if workspace is not None and roots:
        raise click.UsageError("Use either --workspace or --root, not both")
    if pilot_access is not None and workspace is None:
        raise click.UsageError("El pilot requereix un únic --workspace")
    if (pilot_access is None) != (pilot_socket is None):
        raise click.UsageError("El pilot requereix --pilot-access i un sòcol Unix privat --pilot-socket")
    try:
        import uvicorn

        from salabret_review import create_app, create_catalog_app
    except ImportError as error:
        raise click.ClickException(
            "Review web dependencies are not installed"
        ) from error
    try:
        if pilot_access is not None and pilot_socket is not None:
            from salabret_review.pilot import create_pilot_app
            if pilot_socket.parent.stat().st_mode & 0o077:
                raise ValueError("El directori del sòcol del pilot ha de ser privat (chmod 700).")
            application = create_pilot_app(workspace, pilot_access)
        elif workspace is not None:
            application = create_app(workspace)
        else:
            application = create_catalog_app(roots or (Path.cwd(),))
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    if pilot_socket is not None:
        uvicorn.run(application, uds=str(pilot_socket))
    else:
        uvicorn.run(application, host=host, port=port)


@review_group.command("export")
@click.option('--exported-by', help='Name to record on this exported dataset.')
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
    exported_by: str | None,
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
                exported_by=exported_by,
            )
        elif output.suffix.lower() in {".geojson", ".json"}:
            service.export_geojson(
                selected_collection_id,
                output,
                reviewed_only=reviewed_only,
                overlap_area_tolerance=overlap_tolerance,
                exported_by=exported_by,
            )
        else:
            raise ValueError("Review output must be .geojson or .gpkg")
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Exported: {output}")
