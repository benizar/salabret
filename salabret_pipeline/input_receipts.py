"""Content identities for closed local vector inputs; paths are configuration, not evidence."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any

from .project import ProjectContext

VECTOR_FORMATS = {'.gpkg', '.geojson'}


def vector_specs(pipeline: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield only semantic vector-source slots, including partial test overrides."""
    for spec in (pipeline.get('source'), pipeline.get('parcels'),
                 (pipeline.get('spatial_context') or {}).get('source')):
        if isinstance(spec, dict) and spec.get('path'):
            yield spec


def closed_vector_digest(path: Path) -> str:
    """Hash the actual bytes, rejecting an active SQLite journal or a concurrent change."""
    def check_journal() -> None:
        if path.suffix.lower() == '.gpkg':
            for suffix in ('-wal', '-journal'):
                journal = path.with_name(path.name + suffix)
                if journal.exists() and journal.stat().st_size:
                    raise ValueError(f'Tanca el GeoPackage abans de verificar-ne el contingut: {path.name}')

    check_journal()
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    after = path.stat()
    check_journal()
    if (before.st_dev, before.st_ino, before.st_size, before.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_ctime_ns):
        raise ValueError(f'La font ha canviat durant la lectura: {path.name}')
    return digest


def check_vectors(context: ProjectContext, roots: tuple[Path, ...] | None = None, *, pin: bool = False,
                  checked: dict[Path, str] | None = None, previous: ProjectContext | None = None) -> dict[Path, str]:
    """Verify recorded file SHAs or explicitly pin newly chosen inputs when saving a project."""
    cache = {} if checked is None else checked
    verified = {}
    pipeline = context.config['pipeline']
    prior = {previous.resolve_input_path(s['path']): s['file_sha256'] for s in vector_specs(previous.config['pipeline'])
             if 'file_sha256' in s} if previous else {}
    for spec in vector_specs(pipeline):
        if spec.get('enabled') is False or (spec is pipeline.get('spatial_context', {}).get('source') and not pipeline['spatial_context'].get('enabled')):
            continue
        path = context.resolve_input_path(spec['path'])
        expected = prior.get(path) if previous else spec.get('file_sha256')
        if expected is None and not pin:
            continue
        if path.suffix.lower() not in VECTOR_FORMATS or roots is not None and not any(path.is_relative_to(r.resolve()) for r in roots):
            raise ValueError('Font vectorial fora de les arrels permeses o format no compatible.')
        if path not in cache:
            cache[path] = closed_vector_digest(path)
        if expected is not None and cache[path] != expected:
            raise ValueError(f'El SHA-256 de {path.name} no coincideix amb el del projecte.')
        verified[path] = cache[path]
        if pin:
            spec['file_sha256'] = cache[path]
    return verified


def vector_reference(path: Path, roots: Mapping[str, Path]) -> tuple[str, dict[str, Any]]:
    """Name a vector inside its most specific approved root, without hashing for a size estimate."""
    candidates = [(len(r.resolve().parts), key, r.resolve()) for key, r in roots.items() if path.is_relative_to(r.resolve())]
    if not candidates or path.suffix.lower() not in VECTOR_FORMATS or not path.is_file():
        raise ValueError('Cal una font vectorial en una arrel de dades amb nom.')
    _, key, root = max(candidates)
    relative = path.relative_to(root).as_posix()
    token = hashlib.sha256(json.dumps([key, relative]).encode()).hexdigest()
    return f'data/linked/{token}{path.suffix.lower()}', {'kind':'vector','root':key,'path':relative,'bytes':path.stat().st_size}


def resolve_vector_reference(token: str, ref: dict[str, Any], roots: Mapping[str, Path]) -> Path:
    """Resolve a portable vector by root, confined path and content, never by basename."""
    if not isinstance(ref.get('root'), str) or not isinstance(ref.get('path'), str):
        raise ValueError('Referència vectorial no vàlida.')
    root = roots.get(ref['root'])
    if root is None:
        raise ValueError('Falta l’arrel de la font vectorial referenciada.')
    sha = ref.get('sha256')
    if not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}',sha):
        raise ValueError('SHA-256 vectorial no vàlid.')
    rel = PurePosixPath(ref['path'])
    if rel.is_absolute() or '..' in rel.parts or rel.as_posix() != ref['path'] or '\\' in ref['path'] or ':' in ref['path']:
        raise ValueError('Ruta vectorial referenciada no vàlida.')
    path = (root / rel).resolve()
    expected, actual = vector_reference(path, {ref['root']:root})
    if token != expected or {**actual,'sha256':sha} != ref or closed_vector_digest(path) != sha:
        raise ValueError(f'La font vectorial o el SHA-256 no coincideix: {rel}')
    return path
