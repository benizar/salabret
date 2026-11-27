"""Local VRT dependencies shared by indexing, browsing and project transport."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import posixpath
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
        sources.append((element, source.resolve()))
    if not sources:
        raise ValueError(f"VRT contains no local source datasets: {path}")
    return tree, sources


def raster_dependencies(
    path: Path, *, allowed_roots: tuple[Path, ...] | None = None,
) -> tuple[Path, ...]:
    """Return a local raster's complete file dependency graph, rejecting cycles."""
    found: set[Path] = set()

    def visit(candidate: Path, parents: frozenset[Path]) -> None:
        resolved = candidate.resolve()
        if allowed_roots is not None and not any(
            resolved.is_relative_to(root.resolve()) for root in allowed_roots
        ):
            raise ValueError(f"VRT dependency is outside approved input roots: {resolved}")
        if resolved in parents:
            raise ValueError(f"Cyclic VRT dependency: {resolved}")
        if not resolved.is_file():
            raise FileNotFoundError(f"Raster dependency not found: {resolved}")
        if resolved in found:
            return
        found.add(resolved)
        if resolved.suffix.lower() == ".vrt":
            _tree, sources = vrt_sources(resolved)
            for _element, source in sources:
                visit(source, parents | {resolved})

    visit(path, frozenset())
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
