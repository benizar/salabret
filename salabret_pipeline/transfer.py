"""Self-contained project archives shared by the CLI and web application."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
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
from salabret_provenance import export_attribution

from .project import ProjectContext, validate_project_slug
from .input_receipts import closed_vector_digest, resolve_vector_reference, vector_reference, vector_specs
from .activity import ACTIVITY_FILE, detach_activity_snapshot
from .calades import project_calades
from .shared_imagery import resolve_reference, shared_reference, verify_plan_imagery, vrt_fingerprint
from .imagery.dependencies import raster_dependencies, vrt_sources
import posixpath
import xml.etree.ElementTree as ET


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
_SHARED_MODELS = 'sandbox/.shared-model-cache'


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


@dataclass
class ArchivePlan:
    """Stat-only size estimates; SQLite snapshots and ZIP overhead may change the result."""

    entries: dict[str, tuple[Path, bytes | None, str]]
    manifest: dict[str, Any]
    sizes: dict[str, int]
    vector_files: dict[Path, str | None]

    def summary(self) -> dict[str, Any]:
        """Summarize packaged and externally referenced bytes, counted once across plans."""
        references = self.manifest.get('references', {})
        vectors = self.manifest.get('vector_references', {})
        return {'mode': self.manifest['mode'], 'file_count':len(self.entries),
                'estimated_bytes':sum(self.sizes.values()), 'categories':self.sizes,
                'linked_vrts':len(references), 'linked_bytes':self.manifest.get('linked_bytes', 0),
                'linked_vectors':len(vectors), 'linked_vector_bytes':sum(ref['bytes'] for ref in vectors.values()),
                'omitted_raster_bytes':self.manifest.get('omitted_raster_bytes', 0),
                'area_sources':list(self.manifest.get('area_sources', {}).values())}


def plan_project_archive(
    context: ProjectContext,
    *,
    mode: str = 'full',
    allowed_input_roots: tuple[Path, ...] | None = None,
    named_roots: Mapping[str, Path] | None = None,
) -> ArchivePlan:
    """Resolve archive members without reading raster tiles, model weights or creating a ZIP."""
    if mode not in {'full', 'linked', 'area', 'reference'}:
        raise ValueError('Tipus de paquet desconegut.')
    if context.root.is_symlink() or context.layout.calada_id != 'inicial':
        raise ValueError('Obri el projecte original per empaquetar totes les calades.')
    allowed = allowed_input_roots if allowed_input_roots is not None else (
        tuple(named_roots.values()) if named_roots is not None else None)
    documents = {Path("project.yaml"): deepcopy(context.config)}
    named = [c for c in project_calades(context) if c.layout.calada_id != 'inicial']
    for calada in named:
        documents[calada.layout.config_path.relative_to(context.root)] = deepcopy(calada.config)
    for path in context.layout.tests_dir.rglob('test.yaml'):
        if not path.resolve().is_relative_to(context.root):
            raise ValueError(f'Archive link escapes its data directory: {path}')
        documents[path.relative_to(context.root)] = _mapping(path)
    original_documents = deepcopy(documents)
    approved = (context.root, *allowed) if allowed is not None else None
    verified: dict[Path, dict[str, Any]] = {}
    plans = [context, *named]
    for plan in plans:
        verify_plan_imagery(plan, approved, checked=verified)
    area_sources: dict[str, dict[str, Any]] = {}
    area_vrts = {}
    if mode == 'area':
        if context.data_only and not named:
            raise ValueError('Desa un pla de calada per delimitar una còpia de zona.')
        from .imagery.area import include_recorded_windows, plan_windows, subset_vrt
        from .project import RunSpec
        from .project_test import load_project_test

        regions: dict[Path, set] = {}
        runs = [(c, RunSpec.from_config(c.config)) for c in (context, *named) if not c.data_only]
        runs.extend(load_project_test(context, p) for p in documents if p.name == 'test.yaml')
        for plan, spec in runs:
            paths, crs, resolution, windows = plan_windows(plan, spec, approved)
            for path in paths:
                regions.setdefault(path, set()).update((crs, resolution, bounds) for bounds in windows)
        include_recorded_windows(context, (_mapping(p) for p in context.root.rglob('run.yaml') if p.resolve().is_relative_to(context.root)), regions)
        for path, windows in regions.items():
            area_vrts[path] = subset_vrt(path, windows, approved)
    dependencies: dict[Path, Path] = {}
    references: dict[str, dict[str, Any]] = {}
    vector_refs: dict[str, dict[str, Any]] = {}
    vector_files: dict[Path, str | None] = {}
    tokens: dict[Path, str] = {}
    linked_files: dict[Path, int] = {}
    raster_files: set[Path] = set()
    has_pins = False

    def relocate(value: str, key: str) -> str:
        source = (
            context.resolve_shared_cache_path(value)
            if key in _CACHE_KEYS else context.resolve_input_path(value)
        )
        if source.is_relative_to(context.root.resolve()):
            return source.relative_to(context.root.resolve()).as_posix()
        shared = key in _CACHE_KEYS and value.startswith("repository://")
        if allowed is not None and not shared and not any(
            source.is_relative_to(root.resolve()) for root in allowed
        ):
            raise ValueError(f"External input is outside storage.input_roots: {value}")
        if mode in {'linked','reference'} and key == 'model_cache_dir' and value == 'repository://sandbox/models':
            return _SHARED_MODELS
        if mode in {'linked','reference'} and key == 'vrt_folder':
            if source not in tokens:
                token, ref = shared_reference(source, named_roots or {}, sizes=linked_files)
                references[token], tokens[source] = ref, token
            return tokens[source]
        if not source.exists() and key not in _CACHE_KEYS:
            raise ValueError(f"External project dependency not found: {source}")
        if source not in dependencies:
            identifier = hashlib.sha256(str(source).encode()).hexdigest()[:16]
            parent = "sandbox" if key in _CACHE_KEYS else "data"
            dependencies[source] = Path(parent) / "transfer" / identifier / source.name
        return dependencies[source].as_posix()

    def rewrite(node: Any) -> None:
        nonlocal has_pins
        if isinstance(node, dict):
            if node.get('type') == 'geotiff_collection' and 'vrt_fingerprints' in node:
                has_pins = True
            for key, value in list(node.items()):
                if key in _PATH_KEYS and isinstance(value, str) and value:
                    node[key] = relocate(value, key)
                elif key in {"folders", "paths"} and isinstance(value, list):
                    role = 'vrt_folder' if node.get('type') == 'geotiff_collection' else key
                    node[key] = [relocate(item, role) for item in value]
                    if role == 'vrt_folder':
                        resolved = [context.resolve_input_path(item) for item in value]
                        raster_files.update(resolved)
                        if mode == 'area':
                            node['area_sources'] = [area_vrts[p][2] for p in resolved]
                else:
                    rewrite(value)
        elif isinstance(node, list):
            for value in node:
                rewrite(value)

    for document in documents.values():
        pipeline = document.get('pipeline') or document.get('overrides', {}).get('pipeline', {})
        for spec in vector_specs(pipeline):
            path = context.resolve_input_path(spec['path'])
            expected = spec.get('file_sha256')
            if approved is not None and not any(path.is_relative_to(r.resolve()) for r in approved):
                raise ValueError(f'External input is outside storage.input_roots: {path}')
            if expected:
                if path in vector_files and vector_files[path] not in (None,expected):
                    raise ValueError(f'Empremtes incompatibles entre plans: {path.name}')
                vector_files[path] = expected
            if mode == 'reference' and not path.is_relative_to(context.root):
                token, ref = vector_reference(path, named_roots or {})
                vector_refs[token] = ref
                vector_files.setdefault(path, None)
                spec['path'] = token  # Now project-relative; generic relocation leaves it alone.
        rewrite(document)

    def locate_dependency(source: Path) -> Path:
        if source.is_relative_to(context.root.resolve()):
            return source.relative_to(context.root.resolve())
        if source in dependencies:
            return dependencies[source]
        for parent in source.parents:
            if parent in dependencies:
                return dependencies[parent] / source.relative_to(parent)
        return Path(relocate(str(source), "path"))
    portable = ProjectContext(context.layout, documents[Path("project.yaml")])
    hashes = {context.config_sha256: portable.config_sha256}
    for calada in named:
        path = calada.layout.config_path.relative_to(context.root)
        hashes[calada.config_sha256] = ProjectContext(calada.layout, documents[path]).config_sha256
    for path, document in documents.items():
        if path == Path("project.yaml") or path.parts[0] == 'calades':
            continue
        before = context.with_overrides(original_documents[path].get("overrides", {}))
        after = portable.with_overrides(document.get("overrides", {}))
        hashes[before.config_sha256] = after.config_sha256

    entries: dict[str, tuple[Path, bytes | None, str]] = {}
    sizes = dict.fromkeys(('project', 'imagery', 'results', 'run_cache', 'shared_caches'), 0)

    def register(path: Path, relative: Path, category: str = 'project', data: bytes | None = None) -> None:
        name = relative.as_posix()
        if name in entries:
            if entries[name][0] != path:
                raise ValueError(f'Conflicting archive dependency: {name}')
            return
        if name in references or name in vector_refs or name == _SHARED_MODELS:
            raise ValueError(f'Reserved archive path: {name}')
        if path.suffix.lower() == '.vrt':
            if path in area_vrts:
                tree, sources, provenance = area_vrts[path]
                area_sources[name] = provenance
            else:
                graph = raster_dependencies(path, allowed_roots=approved)
                if mode != 'full' and any(not p.is_relative_to(context.root) for p in graph):
                    raise ValueError('Hi ha un VRT addicional fora de l’abast del paquet. Tria la còpia completa.')
                tree, sources = vrt_sources(path)
            raster_files.update(src for _,src in sources)
            relocated = {src:posixpath.relpath(locate_dependency(src), relative.parent) for src in {s for _,s in sources}}
            for element, src in sources:
                element.text = relocated[src]
                element.set('relativeToVRT', '1')
            data = ET.tostring(tree.getroot(), encoding='utf-8', xml_declaration=True)
        if path in raster_files:
            category = 'imagery'
        elif category == 'project' and relative.parts[0] == 'dist':
            category = 'results'
        elif category == 'project' and relative.parts[0] == 'sandbox':
            category = 'run_cache'
        if path.name == 'run.yaml':
            try:
                manifest = _mapping(path)
            except (ValueError, yaml.YAMLError, UnicodeError):
                manifest = {}
            run = manifest.get('run', {})
            old = run.get('project_config_sha256') if isinstance(run, dict) else None
            if old in hashes and hashes[old] != old:
                run.setdefault('transfer_original_config_sha256', old)
                run['project_config_sha256'] = hashes[old]
                data = _yaml_bytes(manifest)
        entries[name] = (path, data, category)

    from .imagery.receipts import recorded_cache_files
    omitted = recorded_cache_files(plans) if mode == 'reference' else set()
    omitted_bytes = 0
    for path, relative in _files(context.root):
        if path in omitted:
            omitted_bytes += path.stat().st_size
            continue
        register(path, relative, data=_yaml_bytes(documents[relative]) if relative in documents else None)
    copied: set[Path] = set()
    while pending := set(dependencies) - copied:
        for source in sorted(pending):
            destination = dependencies[source]
            copied.add(source)
            category = 'shared_caches' if destination.parts[0] == 'sandbox' else 'project'
            if source.is_dir():
                for path, relative in _files(source):
                    register(path, destination / relative, category)
            elif source.is_file():
                register(source, destination, category)
                if source.suffix.lower() == '.shp':
                    for sidecar in sorted(source.parent.glob(f'{source.stem}.*')):
                        if sidecar != source and sidecar.is_file():
                            if sidecar.is_symlink():
                                raise ValueError(f'Unsafe shapefile sidecar: {sidecar}')
                            register(sidecar, destination.with_name(sidecar.name))
    # Classify after the complete VRT graph is known, including local source
    # tiles that precede their descriptor.
    for path, data, category in entries.values():
        size = len(data) if data is not None else path.stat().st_size
        if path in raster_files:
            category = 'imagery'
        sizes[category] += size
    if len(entries) >= MAX_FILES:
        raise ValueError('El paquet supera el límit de fitxers.')
    return ArchivePlan(entries, {'format':FORMAT, 'schema_version':3 if mode == 'reference' else 2 if mode != 'full' or has_pins else 1,
        'mode':mode, 'slug':context.layout.slug, 'original_config_sha256':context.config_sha256,
        'portable_config_sha256':portable.config_sha256, 'references':references, 'linked_bytes':sum(linked_files.values()),
        'area_sources':area_sources,'vector_references':vector_refs,'omitted_raster_bytes':omitted_bytes,
        'dependencies':{str(k):v.as_posix() for k,v in dependencies.items()}}, sizes, vector_files)


def export_project(context: ProjectContext, output: Path, *, allowed_input_roots: tuple[Path, ...] | None = None,
                   exported_by: str | None = None, mode: str = 'full', named_roots: Mapping[str, Path] | None = None,
                   max_bytes: int | None = None) -> Path:
    """Write the selected snapshot atomically, bounding both estimated and actual bytes."""
    attribution = export_attribution(exported_by) if exported_by is not None else None
    output = output.resolve()
    if output.is_relative_to(context.root.resolve()):
        raise ValueError('Write project archives outside the project directory')
    if output.exists():
        raise FileExistsError(f'Archive already exists: {output}')
    plan = plan_project_archive(context, mode=mode, allowed_input_roots=allowed_input_roots, named_roots=named_roots)
    estimate = sum(plan.sizes.values())
    if max_bytes is not None and estimate > max_bytes:
        raise ValueError(f'El paquet supera el límit configurat ({estimate:,} > {max_bytes:,} bytes).')
    output.parent.mkdir(parents=True, exist_ok=True)
    if estimate > shutil.disk_usage(output.parent).free:
        raise ValueError('Espai lliure insuficient per al pressupost sense comprimir del paquet.')
    checked: dict[Path, str] = {}
    for path, expected in plan.vector_files.items():
        actual = closed_vector_digest(path)
        checked[path] = actual
        if expected and actual != expected:
            raise ValueError(f'El SHA-256 de {path.name} no coincideix amb el del projecte.')
        if mode == 'reference' and not path.is_relative_to(context.root):
            token, _ = vector_reference(path, named_roots or {})
            plan.manifest['vector_references'][token]['sha256'] = actual
    if mode == 'reference':
        from .imagery.receipts import verify_inputs
        for saved in project_calades(context):
            verify_inputs(saved, (context.root, *(named_roots or {}).values()), checked=checked)
    with tempfile.TemporaryDirectory(prefix=".salabret-export-", dir=output.parent) as work:
        temporary = Path(work) / "project.zip"
        entries: dict[str, dict[str, Any]] = {}
        written = 0
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED,
                             allowZip64=True) as archive:
            def add(path: Path, relative: Path, data: bytes | None = None) -> None:
                nonlocal written
                name = relative.as_posix()
                if name in entries:
                    raise ValueError(f"Conflicting archive dependency: {name}")
                snapshot = Path(work) / "snapshot.sqlite"
                with path.open("rb") as stream:
                    sqlite = stream.read(16) == b"SQLite format 3\x00"
                if data is None and sqlite and path not in plan.vector_files:
                    with closing(sqlite3.connect(
                        f"{path.resolve().as_uri()}?mode=ro", uri=True,
                    )) as source, closing(sqlite3.connect(snapshot)) as target:
                        snapshot_size = source.execute('PRAGMA page_size').fetchone()[0] * source.execute('PRAGMA page_count').fetchone()[0]
                        if max_bytes is not None and written + snapshot_size > max_bytes:
                            raise ValueError('La instantània SQLite supera el límit del paquet.')
                        source.backup(target)
                        if name == ACTIVITY_FILE:
                            detach_activity_snapshot(target)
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
                                if max_bytes is not None and written + size + len(chunk) > max_bytes:
                                    raise ValueError('El paquet supera el límit configurat.')
                                target.write(chunk)
                                digest.update(chunk)
                                size += len(chunk)
                written += size
                if plan.vector_files.get(path) and plan.vector_files[path] != digest.hexdigest():
                    raise ValueError(f'La font ha canviat durant la còpia: {path.name}')
                entries[name] = {"sha256": digest.hexdigest(), "size": size}
                if snapshot.exists():
                    snapshot.unlink()

            for name, (path, data, _) in plan.entries.items():
                add(path, Path(name), data)
            descriptor = json.dumps({**plan.manifest,
                **({'salabret_export': attribution} if attribution else {}),
                'files':entries}, ensure_ascii=False).encode()
            if len(descriptor) > 16 * 1024**2 or max_bytes is not None and written + len(descriptor) > max_bytes:
                raise ValueError('El paquet i el manifest superen el límit configurat.')
            archive.writestr(MANIFEST, descriptor)
        if max_bytes is not None and temporary.stat().st_size > max_bytes:
            raise ValueError('El ZIP supera el límit configurat.')
        # A hard link publishes atomically and refuses to replace an existing file.
        output.hardlink_to(temporary)
    return output


def import_project(
    archive_path: Path,
    projects_root: Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    named_roots: Mapping[str, Path] | None = None,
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
            unpacked = sum(member.file_size for member in members)
            if unpacked > max_bytes:
                raise ValueError("Unpacked project exceeds the transfer size limit")
            if MANIFEST not in names or archive.getinfo(MANIFEST).file_size > 16 * 1024**2:
                raise ValueError("Missing or oversized Salabret transfer manifest")
            manifest = json.loads(archive.read(MANIFEST))
            if not isinstance(manifest, dict):
                raise ValueError("Expected a Salabret transfer manifest mapping")
            version = manifest.get('schema_version')
            if (manifest.get('format') != FORMAT or version not in (1, 2, 3)
                    or version == 2 and manifest.get('mode') not in ('linked','full','area')
                    or version == 3 and manifest.get('mode') != 'reference'):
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
            if any(ACTIVITY_FILE + suffix in files for suffix in ('-wal','-shm','-journal')):
                raise ValueError('El registre de sessions del paquet ha de ser una instantània tancada.')
            if unpacked > shutil.disk_usage(projects_root).free:
                raise ValueError('Espai lliure insuficient a la carpeta de projectes per restaurar el paquet descomprimit.')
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
                for calada in project_calades(context):
                    _require_local_inputs(calada.config, calada)
                for path in context.layout.tests_dir.rglob("test.yaml"):
                    document = _mapping(path)
                    _require_local_inputs(document, context)
                    context.with_overrides(document.get("overrides", {}))
                if context.config_sha256 != manifest["portable_config_sha256"]:
                    raise ValueError("Archive configuration checksum mismatch")
                activity = root / ACTIVITY_FILE
                if activity.exists():
                    with closing(sqlite3.connect(activity)) as db:
                        detach_activity_snapshot(db)
                if version in (2,3):
                    _bind_archive_inputs(context, manifest, named_roots or {})
                if version == 3:
                    from .imagery.receipts import verify_inputs
                    rebound = ProjectContext.load(slug, projects_root=Path(work))
                    checked = {}
                    for saved in project_calades(rebound):
                        verify_inputs(saved, (root, *(named_roots or {}).values()), checked=checked)
                # mkdir reserves the name exclusively; rollback removes only our directory.
                destination.mkdir()
                try:
                    for child in root.iterdir():
                        child.rename(destination / child.name)
                except Exception:
                    shutil.rmtree(destination)
                    raise
            return ProjectContext.load(slug, projects_root=projects_root)
    except (zipfile.BadZipFile, KeyError, TypeError, yaml.YAMLError, sqlite3.DatabaseError,
            json.JSONDecodeError, UnicodeError) as error:
        raise ValueError(f"Invalid Salabret project archive: {error}") from error


def _bind_archive_inputs(context: ProjectContext, manifest: dict[str, Any], roots: Mapping[str, Path]) -> None:
    """Rebind verified VRTs and recompute pins for newly extracted, localised VRTs."""
    refs = manifest.get('references')
    if not isinstance(refs, dict) or len(refs) > MAX_FILES or (manifest['mode'] not in {'linked','reference'} and refs):
        raise ValueError('Inventari de referències no vàlid.')
    bound: dict[str, Path] = {}
    used: set[str] = set()
    vectors = manifest.get('vector_references', {})
    if not isinstance(vectors, dict) or len(vectors) > MAX_FILES or (manifest['mode'] != 'reference' and vectors):
        raise ValueError('Inventari vectorial no vàlid.')
    vector_bound = {}
    for token, ref in vectors.items():
        if not isinstance(ref, dict) or context.resolve_path(token).exists():
            raise ValueError('Referència vectorial no vàlida.')
        vector_bound[token] = resolve_vector_reference(token, ref, roots)
    for token, ref in refs.items():
        if context.resolve_path(token).exists():
            raise ValueError('Una referència vinculada també té un fitxer dins del paquet.')
        bound[token] = resolve_reference(token, ref, roots)

    def bind(doc: dict[str, Any]) -> None:
        paths = doc.get('paths', {})
        if manifest['mode'] in {'reference','linked'} and paths.get('model_cache_dir') == _SHARED_MODELS:
            # Only this fixed destination is allowed, never a cache location supplied by an archive.
            paths['model_cache_dir'] = 'repository://sandbox/models'
        for spec in vector_specs(doc.get('pipeline', {})):
            token = spec['path']
            if token in vector_bound:
                if spec.get('file_sha256', vectors[token]['sha256']) != vectors[token]['sha256']:
                    raise ValueError('El vector no té l’empremta del pla.')
                spec.update(path=str(vector_bound[token]), file_sha256=vectors[token]['sha256'])
                used.add(token)
            elif manifest['mode'] == 'reference' and token.startswith('data/linked/'):
                raise ValueError('Falta una referència vectorial al manifest.')
        for src in doc.get('pipeline', {}).get('imagery', {}).get('sources', []):
            if not isinstance(src, dict) or src.get('type') != 'geotiff_collection':
                continue
            files = src.get('folders', [])
            if not isinstance(files, list) or not all(isinstance(f,str) for f in files):
                raise ValueError('Llista de fitxers del mosaic no vàlida.')
            if any(f.startswith('data/linked/') and f not in refs and not context.resolve_path(f).is_file() for f in files):
                raise ValueError('Falta la referència del VRT vinculat al manifest.')
            if 'vrt_fingerprints' not in src and 'area_sources' not in src and not any(f in refs for f in files):
                continue
            fingerprints = []
            for f in files:
                if f in refs:
                    used.add(f)
                    fingerprints.append({k:v for k,v in refs[f].items() if k not in ('path','root')})
                else:
                    fingerprints.append(vrt_fingerprint(context.resolve_path(f), (context.root,)))
            src['folders'] = [str(bound[f]) if f in bound else f for f in files]
            src['vrt_fingerprints'] = fingerprints
            if len(files) == 1 and files[0] not in refs and src.get('area_sources'):
                meta = doc['pipeline'].setdefault('input_metadata', {}).setdefault('imagery_sources', {})
                file_bytes = context.resolve_path(files[0]).stat().st_size
                meta.update(file_bytes=file_bytes, source_file_bytes=fingerprints[0]['bytes'] - file_bytes,
                            dependencies=fingerprints[0]['file_count'])

    hashes: dict[str, str] = {}
    initial = None
    for old in project_calades(context):
        config = deepcopy(old.config)
        bind(config)
        revised = ProjectContext(old.layout, config)
        hashes[old.config_sha256] = revised.config_sha256
        old.layout.config_path.write_bytes(_yaml_bytes(config))
        if initial is None:
            initial = revised
    for path in context.layout.tests_dir.rglob('test.yaml'):
        doc = _mapping(path)
        overrides = doc.get('overrides', {})
        before = context.with_overrides(overrides).config_sha256
        bind(overrides)
        hashes[before] = initial.with_overrides(overrides).config_sha256
        path.write_bytes(_yaml_bytes(doc))
    if used != refs.keys() | vectors.keys():
        raise ValueError('L’inventari conté referències no utilitzades per cap configuració.')
    for path in context.root.rglob('run.yaml'):
        record = _mapping(path)
        run = record.get('run', {})
        old = run.get('project_config_sha256')
        if old in hashes and hashes[old] != old:
            run.setdefault('transfer_original_config_sha256', old)
            run['project_config_sha256'] = hashes[old]
            path.write_bytes(_yaml_bytes(record))
