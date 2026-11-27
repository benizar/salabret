"""Self-contained project archives shared by the CLI and web application."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
import tempfile
from typing import Any
import zipfile

import yaml

from .project import ProjectContext, validate_project_slug
from .imagery.dependencies import portable_vrt, raster_dependencies


FORMAT = "salabret-project"
MANIFEST = "salabret-transfer.json"
DEFAULT_MAX_BYTES = 100 * 1024**3
MAX_FILES = 100_000
_PATH_KEYS = frozenset({
    "path", "folders", "cache_root", "model_cache_dir", "checkpoint_path",
    "weights_path",
})
_CACHE_KEYS = frozenset({"cache_root", "model_cache_dir"})
_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache"})


def _files(root: Path) -> Iterator[tuple[Path, Path]]:
    """Walk a tree, materializing internal file links without following escapes."""
    boundary = root.resolve()

    def visit(directory: Path, ancestors: frozenset[Path]) -> Iterator[tuple[Path, Path]]:
        resolved = directory.resolve()
        if not resolved.is_relative_to(boundary) or resolved in ancestors:
            raise ValueError(f"Unsafe directory link in project archive: {directory}")
        for path in sorted(directory.iterdir()):
            if path.name in _SKIP_DIRS:
                continue
            if not path.resolve().is_relative_to(boundary):
                raise ValueError(f"Archive link escapes its data directory: {path}")
            if path.is_dir():
                yield from visit(path, ancestors | {resolved})
            elif path.is_file():
                if any(
                    path.name.endswith(suffix)
                    and path.with_name(path.name[:-len(suffix)]).is_file()
                    for suffix in ("-wal", "-shm", "-journal")
                ):
                    continue
                yield path, path.relative_to(root)
            else:
                raise ValueError(f"Unsupported archive entry: {path}")

    yield from visit(root, frozenset())


def _mapping(path: Path) -> dict[str, Any]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a YAML mapping: {path}")
    return value


def _yaml_bytes(value: Mapping[str, Any]) -> bytes:
    return yaml.safe_dump(dict(value), allow_unicode=True, sort_keys=False).encode()


def _require_local_inputs(node: Any, context: ProjectContext) -> None:
    """Require executable configuration in an imported archive to be local."""
    if isinstance(node, dict):
        for key, value in node.items():
            values = (
                [value] if key in _PATH_KEYS and isinstance(value, str)
                else value if key in {"folders", "paths"} and isinstance(value, list)
                else []
            )
            for path in values:
                context.resolve_path(path)
            _require_local_inputs(value, context)
    elif isinstance(node, list):
        for value in node:
            _require_local_inputs(value, context)


def export_project(
    context: ProjectContext,
    output: Path,
    *,
    allowed_input_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Archive all project state and local dependencies without changing the source.

    External data is copied into project-relative directories. Shared model and
    imagery caches are included when present. SQLite backup captures committed
    decisions even when a GeoPackage is using a write-ahead log.
    """
    output = output.resolve()
    if output.is_relative_to(context.root.resolve()):
        raise ValueError("Write project archives outside the project directory")
    if output.exists():
        raise FileExistsError(f"Archive already exists: {output}")
    if context.root.is_symlink():
        raise ValueError("Cannot archive a symlinked project directory")
    documents = {Path("project.yaml"): deepcopy(context.config)}
    documents.update({
        path.relative_to(context.root): _mapping(path)
        for path in context.layout.tests_dir.rglob("test.yaml")
    })
    original_documents = deepcopy(documents)
    dependencies: dict[Path, Path] = {}

    def relocate(value: str, key: str) -> str:
        source = (
            context.resolve_shared_cache_path(value)
            if key in _CACHE_KEYS else context.resolve_input_path(value)
        )
        if source.is_relative_to(context.root.resolve()):
            return source.relative_to(context.root.resolve()).as_posix()
        shared = key in _CACHE_KEYS and value.startswith("repository://")
        if allowed_input_roots is not None and not shared and not any(
            source.is_relative_to(root.resolve()) for root in allowed_input_roots
        ):
            raise ValueError(f"External input is outside storage.input_roots: {value}")
        if not source.exists() and key not in _CACHE_KEYS:
            raise ValueError(f"External project dependency not found: {source}")
        if source not in dependencies:
            identifier = hashlib.sha256(str(source).encode()).hexdigest()[:16]
            parent = "sandbox" if key in _CACHE_KEYS else "data"
            dependencies[source] = Path(parent) / "transfer" / identifier / source.name
        return dependencies[source].as_posix()

    def rewrite(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in _PATH_KEYS and isinstance(value, str) and value:
                    node[key] = relocate(value, key)
                elif key in {"folders", "paths"} and isinstance(value, list):
                    node[key] = [relocate(item, key) for item in value]
                else:
                    rewrite(value)
        elif isinstance(node, list):
            for value in node:
                rewrite(value)

    for document in documents.values():
        rewrite(document)

    def locate_dependency(source: Path) -> Path:
        if source.is_relative_to(context.root.resolve()):
            return source.relative_to(context.root.resolve())
        for parent in sorted(dependencies, key=lambda item: len(item.parts), reverse=True):
            if source.is_relative_to(parent):
                return dependencies[parent] / source.relative_to(parent)
        return Path(relocate(str(source), "path"))
    portable = ProjectContext(context.layout, documents[Path("project.yaml")])
    hashes = {context.config_sha256: portable.config_sha256}
    for path, document in documents.items():
        if path == Path("project.yaml"):
            continue
        before = context.with_overrides(original_documents[path].get("overrides", {}))
        after = portable.with_overrides(document.get("overrides", {}))
        hashes[before.config_sha256] = after.config_sha256

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".salabret-export-", dir=output.parent) as work:
        temporary = Path(work) / "project.zip"
        entries: dict[str, dict[str, Any]] = {}
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED,
                             allowZip64=True) as archive:
            def add(path: Path, relative: Path, data: bytes | None = None) -> None:
                name = relative.as_posix()
                if name in entries:
                    raise ValueError(f"Conflicting archive dependency: {name}")
                if path.suffix.lower() == ".vrt":
                    approved = (
                        (context.root, *allowed_input_roots)
                        if allowed_input_roots is not None else None
                    )
                    raster_dependencies(path, allowed_roots=approved)
                    data = portable_vrt(path, relative, locate_dependency)
                snapshot = Path(work) / "snapshot.sqlite"
                with path.open("rb") as stream:
                    sqlite = stream.read(16) == b"SQLite format 3\x00"
                if data is None and sqlite:
                    with closing(sqlite3.connect(
                        f"{path.resolve().as_uri()}?mode=ro", uri=True,
                    )) as source, closing(sqlite3.connect(snapshot)) as target:
                        source.backup(target)
                    source_path = snapshot
                else:
                    source_path = path
                digest = hashlib.sha256()
                size = 0
                with archive.open(f"project/{name}", "w", force_zip64=True) as target:
                    if data is not None:
                        target.write(data)
                        digest.update(data)
                        size = len(data)
                    else:
                        with source_path.open("rb") as stream:
                            while chunk := stream.read(1024 * 1024):
                                target.write(chunk)
                                digest.update(chunk)
                                size += len(chunk)
                entries[name] = {"sha256": digest.hexdigest(), "size": size}
                if snapshot.exists():
                    snapshot.unlink()

            for path, relative in _files(context.root):
                data = _yaml_bytes(documents[relative]) if relative in documents else None
                if path.name == "run.yaml":
                    try:
                        manifest = _mapping(path)
                    except (ValueError, yaml.YAMLError, UnicodeError):
                        manifest = {}
                    run = manifest.get("run", {})
                    old_hash = (
                        run.get("project_config_sha256")
                        if isinstance(run, dict) else None
                    )
                    if old_hash in hashes and hashes[old_hash] != old_hash:
                        run["transfer_original_config_sha256"] = old_hash
                        run["project_config_sha256"] = hashes[old_hash]
                        data = _yaml_bytes(manifest)
                add(path, relative, data)
            copied: set[Path] = set()
            while pending := set(dependencies) - copied:
                for source in sorted(pending):
                    destination = dependencies[source]
                    copied.add(source)
                    if source.is_dir():
                        for path, relative in _files(source):
                            add(path, destination / relative)
                    elif source.is_file():
                        add(source, destination)
                        if source.suffix.lower() == ".shp":
                            for sidecar in sorted(source.parent.glob(f"{source.stem}.*")):
                                if sidecar != source and sidecar.is_file():
                                    if sidecar.is_symlink():
                                        raise ValueError(f"Unsafe shapefile sidecar: {sidecar}")
                                    add(sidecar, destination.with_name(sidecar.name))
            archive.writestr(MANIFEST, json.dumps({
                "format": FORMAT, "schema_version": 1, "slug": context.layout.slug,
                "original_config_sha256": context.config_sha256,
                "portable_config_sha256": portable.config_sha256,
                "dependencies": {str(key): value.as_posix()
                                 for key, value in dependencies.items()},
                "files": entries,
            }, ensure_ascii=False))
        # A hard link publishes atomically and refuses to replace an existing file.
        output.hardlink_to(temporary)
    return output


def import_project(
    archive_path: Path,
    projects_root: Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> ProjectContext:
    """Validate a complete archive before restoring it without overwriting."""
    projects_root = projects_root.resolve()
    projects_root.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = archive.infolist()
            names = [member.filename for member in members]
            if len(names) > MAX_FILES or len(names) != len(set(names)):
                raise ValueError("Archive contains too many or duplicate entries")
            if sum(member.file_size for member in members) > max_bytes:
                raise ValueError("Unpacked project exceeds the transfer size limit")
            if MANIFEST not in names or archive.getinfo(MANIFEST).file_size > 16 * 1024**2:
                raise ValueError("Missing or oversized Salabret transfer manifest")
            manifest = json.loads(archive.read(MANIFEST))
            if not isinstance(manifest, dict):
                raise ValueError("Expected a Salabret transfer manifest mapping")
            if manifest.get("format") != FORMAT or manifest.get("schema_version") != 1:
                raise ValueError("Unsupported Salabret project archive")
            slug = validate_project_slug(manifest["slug"])
            destination = projects_root / slug
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(f"Project already exists: {slug}")
            files = manifest["files"]
            if not isinstance(files, dict) or "project.yaml" not in files:
                raise ValueError("Archive requires a project configuration")
            if set(names) != {MANIFEST, *(f"project/{name}" for name in files)}:
                raise ValueError("Archive entries do not match the transfer manifest")
            with tempfile.TemporaryDirectory(prefix=".salabret-import-",
                                             dir=projects_root) as work:
                root = Path(work) / slug
                root.mkdir()
                for name, expected in files.items():
                    relative = PurePosixPath(name)
                    if (not name or relative.is_absolute() or ".." in relative.parts
                            or relative.as_posix() != name or "\\" in name
                            or ":" in name):
                        raise ValueError(f"Unsafe archive path: {name}")
                    member = archive.getinfo(f"project/{name}")
                    if (not isinstance(expected, dict)
                            or not isinstance(expected.get("size"), int)
                            or expected["size"] < 0
                            or member.file_size != expected["size"]):
                        raise ValueError(f"Archive size mismatch: {name}")
                    mode = member.external_attr >> 16
                    if member.is_dir() or stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                        raise ValueError(f"Unsupported archive entry: {name}")
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    digest = hashlib.sha256()
                    size = 0
                    with archive.open(member) as source, target.open("xb") as stream:
                        while chunk := source.read(1024 * 1024):
                            size += len(chunk)
                            if size > expected["size"] or size > max_bytes:
                                raise ValueError(f"Archive size mismatch: {name}")
                            digest.update(chunk)
                            stream.write(chunk)
                    if size != expected["size"] or digest.hexdigest() != expected["sha256"]:
                        raise ValueError(f"Archive checksum mismatch: {name}")
                context = ProjectContext.load(slug, projects_root=Path(work))
                for path in root.rglob("*"):
                    if path.is_file() and path.suffix.lower() == ".vrt":
                        raster_dependencies(path, allowed_roots=(root,))
                _require_local_inputs(context.config, context)
                for path in context.layout.tests_dir.rglob("test.yaml"):
                    document = _mapping(path)
                    _require_local_inputs(document, context)
                    context.with_overrides(document.get("overrides", {}))
                if context.config_sha256 != manifest["portable_config_sha256"]:
                    raise ValueError("Archive configuration checksum mismatch")
                # mkdir reserves the name exclusively; rollback removes only our directory.
                destination.mkdir()
                try:
                    for child in root.iterdir():
                        child.rename(destination / child.name)
                except Exception:
                    shutil.rmtree(destination)
                    raise
            return ProjectContext.load(slug, projects_root=projects_root)
    except (zipfile.BadZipFile, KeyError, TypeError, yaml.YAMLError,
            json.JSONDecodeError, UnicodeError) as error:
        raise ValueError(f"Invalid Salabret project archive: {error}") from error
