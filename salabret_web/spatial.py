"""Read-only browsing and header inspection for configured spatial inputs."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

import fiona
import rasterio
from pyproj import CRS
from salabret_pipeline.imagery.dependencies import raster_dependencies

from salabret_pipeline.project import REPOSITORY_ROOT

from .config import InputRoot


_FORMATS = {
    ".gpkg": "GeoPackage",
    ".shp": "Shapefile",
    ".geojson": "GeoJSON",
    ".json": "GeoJSON",
    ".gml": "GML",
    ".fgb": "FlatGeobuf",
    ".sqlite": "SQLite",
    ".kml": "KML",
}
_RASTER_FORMATS = {".vrt": "GDAL VRT", ".tif": "GeoTIFF/COG", ".tiff": "GeoTIFF/COG", ".jp2": "JPEG2000"}


class SpatialBrowser:
    """Browse only named roots and inspect vector dataset headers with Fiona."""

    def __init__(self, roots: tuple[InputRoot, ...]) -> None:
        self._roots = {root.root_id: root for root in roots}

    def roots(self) -> list[dict[str, str]]:
        """Return public root labels and supported dataset extensions."""
        return [
            {"id": root.root_id, "label": root.label}
            for root in self._roots.values()
        ]

    def formats(self, kind: str = "vector") -> list[dict[str, object]]:
        """Return the vector formats visible in the browser."""
        grouped: dict[str, list[str]] = {}
        for extension, label in self._formats(kind).items():
            grouped.setdefault(label, []).append(extension)
        return [
            {"name": name, "extensions": extensions}
            for name, extensions in grouped.items()
        ]

    def list_entries(
        self,
        root_id: str,
        relative_path: str = "",
        kind: str = "vector",
    ) -> dict[str, object]:
        """List immediate directories and supported vector datasets."""
        root = self._root(root_id)
        formats = self._formats(kind)
        directory = self._resolve(root, relative_path, require_directory=True)
        entries: list[dict[str, object]] = []
        for candidate in sorted(directory.iterdir(), key=lambda item: item.name.casefold()):
            if candidate.name.startswith(".") or candidate.is_symlink():
                continue
            child_path = candidate.relative_to(root.path).as_posix()
            if candidate.is_dir():
                entries.append(
                    {"name": candidate.name, "path": child_path, "kind": "directory"}
                )
                continue
            extension = candidate.suffix.lower()
            if candidate.is_file() and extension in formats:
                entries.append(
                    {
                        "name": candidate.name,
                        "path": child_path,
                        "kind": "dataset",
                        "format": formats[extension],
                        "value": self._configuration_value(candidate),
                    }
                )
        parent = None
        if directory != root.path:
            parent = directory.parent.relative_to(root.path).as_posix()
            if parent == ".":
                parent = ""
        current_path = directory.relative_to(root.path).as_posix()
        return {
            "root_id": root.root_id,
            "path": "" if current_path == "." else current_path,
            "parent": parent,
            "entries": entries,
        }

    def inspect(
        self,
        *,
        root_id: str | None = None,
        relative_path: str | None = None,
        value: str | None = None,
        kind: str = "vector",
    ) -> dict[str, object]:
        """Inspect all layers of one approved vector dataset without features."""
        if value is not None:
            root, path = self._locate_value(value)
        else:
            if root_id is None or relative_path is None:
                raise ValueError("Spatial inspection requires a root and path")
            root = self._root(root_id)
            path = self._resolve(root, relative_path, require_directory=False)
        formats = self._formats(kind)
        if path.suffix.lower() not in formats:
            raise ValueError("Unsupported spatial dataset format")
        if kind == "raster":
            try:
                dependencies = raster_dependencies(path, allowed_roots=tuple(item.path for item in self._roots.values()))
                opened = rasterio.open(path)
            except (OSError, ValueError, rasterio.errors.RasterioError) as error:
                raise ValueError(f"Unable to inspect the selected local raster: {error}") from error
            with opened as source:
                return {
                    "dataset": {"name": path.name, "format": formats[path.suffix.lower()],
                                "value": self._configuration_value(path), "root_id": root.root_id,
                                "path": path.relative_to(root.path).as_posix()},
                    "layers": [],
                    "raster": {"crs": source.crs.to_string() if source.crs else None,
                               "width": source.width, "height": source.height, "bands": source.count,
                               "dtype": list(source.dtypes), "resolution": list(source.res),
                               "resolution_m": source.res[0] if source.crs and source.crs.is_projected and source.crs.linear_units in {"metre", "meter"} else None,
                               "dependencies": len(dependencies)},
                }
        try:
            layer_names = fiona.listlayers(path)
            layers = []
            for layer_name in layer_names:
                with fiona.open(path, layer=layer_name) as source:
                    crs_value = source.crs_wkt or source.crs
                    layers.append(
                        {
                            "name": layer_name,
                            "driver": source.driver,
                            "geometry": source.schema.get("geometry"),
                            "crs": (
                                CRS.from_user_input(crs_value).to_string()
                                if crs_value
                                else None
                            ),
                            "fields": [
                                {"name": name, "type": field_type}
                                for name, field_type in source.schema.get(
                                    "properties", {}
                                ).items()
                            ],
                        }
                    )
        except (OSError, ValueError, fiona.errors.FionaError) as error:
            raise ValueError("Unable to inspect the selected spatial dataset") from error
        return {
            "dataset": {
                "name": path.name,
                "format": _FORMATS[path.suffix.lower()],
                "value": self._configuration_value(path),
                "root_id": root.root_id,
                "path": path.relative_to(root.path).as_posix(),
            },
            "layers": layers,
        }

    def _root(self, root_id: str) -> InputRoot:
        try:
            return self._roots[root_id]
        except KeyError as error:
            raise KeyError("Spatial input root not found") from error

    @staticmethod
    def _formats(kind: str) -> dict[str, str]:
        if kind not in {"vector", "raster"}:
            raise ValueError("Spatial dataset kind must be vector or raster")
        return _RASTER_FORMATS if kind == "raster" else _FORMATS

    @staticmethod
    def _resolve(
        root: InputRoot,
        relative_path: str,
        *,
        require_directory: bool,
    ) -> Path:
        if "\\" in relative_path:
            raise ValueError("Spatial browser paths must use POSIX separators")
        relative = PurePosixPath(relative_path or ".")
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Spatial browser path escapes its configured root")
        lexical = root.path.joinpath(*relative.parts)
        current = root.path
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Spatial browser paths cannot contain symlinks")
        try:
            resolved = lexical.resolve(strict=True)
            resolved.relative_to(root.path)
        except (FileNotFoundError, ValueError) as error:
            raise KeyError("Spatial browser entry not found") from error
        if require_directory and not resolved.is_dir():
            raise ValueError("Spatial browser entry is not a directory")
        if not require_directory and not resolved.is_file():
            raise ValueError("Spatial browser entry is not a file")
        return resolved

    def _locate_value(self, value: str) -> tuple[InputRoot, Path]:
        if value.startswith("repository://"):
            relative = PurePosixPath(value.removeprefix("repository://"))
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Invalid repository spatial path")
            candidate = REPOSITORY_ROOT.joinpath(*relative.parts).resolve()
        else:
            candidate_path = Path(value)
            if not candidate_path.is_absolute():
                raise ValueError("Only repository or approved absolute paths can be located")
            candidate = candidate_path.resolve()
        for root in self._roots.values():
            try:
                relative_path = candidate.relative_to(root.path).as_posix()
            except ValueError:
                continue
            return root, self._resolve(
                root,
                relative_path,
                require_directory=False,
            )
        raise KeyError("Spatial dataset is outside configured input roots")

    @staticmethod
    def _configuration_value(path: Path) -> str:
        try:
            relative = path.resolve().relative_to(REPOSITORY_ROOT.resolve())
        except ValueError:
            return str(path.resolve())
        return f"repository://{relative.as_posix()}"
