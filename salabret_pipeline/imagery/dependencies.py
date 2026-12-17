"""Local VRT dependencies shared by indexing, browsing and project transport."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path
import posixpath
from typing import Any
import xml.etree.ElementTree as ET


def vrt_sources(path: Path) -> tuple[ET.ElementTree, list[tuple[ET.Element, Path]]]:
    """Parse local GDAL source references without executing VRT pixel functions."""
    content = path.read_bytes()
    if b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
        raise ValueError(f"VRT document declarations are not supported: {path}")
    try:
        tree = ET.ElementTree(ET.fromstring(content))
    except ET.ParseError as error:
        raise ValueError(f"Invalid VRT XML: {path}") from error
    if tree.getroot().tag != "VRTDataset":
        raise ValueError(f"Expected a GDAL raster VRT: {path}")
    sources: list[tuple[ET.Element, Path]] = []
    # Each RGB/alpha band in a provincial VRT references the same tile names.
    resolved_paths: dict[Path, Path] = {}
    for element in tree.iter():
        if element.tag in {"PixelFunctionCode", "PixelFunctionLanguage"}:
            raise ValueError(f"Executable VRT pixel functions are not supported: {path}")
        if element.tag not in {"SourceFilename", "SourceDataset"}:
            continue
        value = (element.text or "").strip()
        if not value or "://" in value or value.startswith("/vsi"):
            raise ValueError(f"VRT must reference downloaded local files: {value}")
        source = Path(value)
        if not source.is_absolute():
            if element.get("relativeToVRT") != "1":
                raise ValueError("Relative VRT sources must declare relativeToVRT=1")
            source = path.parent / source
        if source not in resolved_paths:
            resolved_paths[source] = source.resolve()
        sources.append((element, resolved_paths[source]))
    if not sources:
        raise ValueError(f"VRT contains no local source datasets: {path}")
    return tree, sources


def raster_dependencies(
    path: Path, *, allowed_roots: tuple[Path, ...] | None = None,
) -> tuple[Path, ...]:
    """Return a local raster's complete file dependency graph, rejecting cycles."""
    found: set[Path] = set()
    roots = tuple(root.resolve() for root in allowed_roots) if allowed_roots is not None else None

    def visit(resolved: Path, parents: frozenset[Path]) -> None:
        if resolved in parents:
            raise ValueError(f"Cyclic VRT dependency: {resolved}")
        if resolved in found:
            return
        if roots is not None and not any(resolved.is_relative_to(root) for root in roots):
            raise ValueError(f"VRT dependency is outside approved input roots: {resolved}")
        if not resolved.is_file():
            raise FileNotFoundError(f"Raster dependency not found: {resolved}")
        found.add(resolved)
        if resolved.suffix.lower() == ".vrt":
            _tree, sources = vrt_sources(resolved)
            for _element, source in sources:
                visit(source, parents | {resolved})

    visit(path.resolve(), frozenset())
    return tuple(sorted(found))


def portable_vrt(
    path: Path, destination: Path, locate: Callable[[Path], Path],
) -> bytes:
    """Rewrite local VRT references relative to their packaged destinations."""
    raster_dependencies(path)
    tree, sources = vrt_sources(path)
    for element, source in sources:
        target = locate(source)
        element.text = posixpath.relpath(target.as_posix(), destination.parent.as_posix())
        element.set("relativeToVRT", "1")
    return ET.tostring(tree.getroot(), encoding="utf-8", xml_declaration=True)


def vrt_fingerprint(source: Path, roots: tuple[Path, ...] | None = None,
                    sizes: dict[Path, int] | None = None) -> dict[str, Any]:
    """Hash VRT XML and the relative inventory, without reading any source pixels."""
    source = source.resolve()
    if source.suffix.lower() != '.vrt':
        raise ValueError('Expected a local VRT descriptor')
    inventory = []
    total = 0
    vrt_hash = ''
    for path in raster_dependencies(source, allowed_roots=roots):
        stat = path.stat()
        if path.suffix.lower() == '.vrt':
            with path.open('rb') as stream:
                value = hashlib.file_digest(stream, 'sha256').hexdigest()
            if path == source:
                vrt_hash = value
        else:
            value = stat.st_mtime_ns
        inventory.append([os.path.relpath(path, source.parent), stat.st_size, value])
        if sizes is not None:
            sizes[path] = stat.st_size
        total += stat.st_size
    return {'file_count':len(inventory), 'bytes':total, 'vrt_sha256':vrt_hash,
            'inventory_sha256':hashlib.sha256(json.dumps(sorted(inventory), separators=(',', ':')).encode()).hexdigest()}
