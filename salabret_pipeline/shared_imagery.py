"""Portable identities for explicitly linked, read-only local VRT collections."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from .imagery.dependencies import vrt_fingerprint
from .project import ProjectContext


def imagery_identity(context: ProjectContext) -> tuple | None:
    """Return the ordered base mosaic and edition, excluding run-specific crop settings."""
    imagery = context.config['pipeline']['imagery']
    selected = next((s for s in imagery.get('sources', []) if s.get('name') == imagery.get('source')), {})
    files = selected.get('folders', [])
    if selected.get('type') != 'geotiff_collection' or not files or not all(str(f).lower().endswith('.vrt') for f in files):
        return None
    return (tuple(context.resolve_input_path(f) for f in files), imagery.get('provider'),
            imagery.get('product'), str(imagery.get('year')))


def require_same_imagery(original: ProjectContext, plan: ProjectContext) -> None:
    """Do not silently rebind a saved local experiment to another imagery edition."""
    base = imagery_identity(original)
    if base is not None and base != imagery_identity(plan):
        raise ValueError('L’ortofoto i l’edició són les del projecte. Per canviar-les, crea un projecte nou.')


def shared_reference(source: Path, roots: Mapping[str, Path], *,
                     sizes: dict[Path, int] | None = None) -> tuple[str, dict[str, Any]]:
    """Return a portable, named mount reference; only its own root can contain dependencies."""
    source = source.resolve(strict=True)
    matches = [(len(path.parts), key, path.resolve()) for key, path in roots.items() if source.is_relative_to(path.resolve())]
    if not matches or source.suffix.lower() != '.vrt':
        raise ValueError('La còpia vinculada necessita un VRT dins d’una arrel de dades amb nom.')
    _, key, root = max(matches)
    relative = source.relative_to(root).as_posix()
    token = hashlib.sha256(json.dumps([key, relative]).encode()).hexdigest()
    ref = {'root':key, 'path':relative, **vrt_fingerprint(source, (root,), sizes)}
    return f'data/linked/{token}.vrt', ref


def verify_plan_imagery(context: ProjectContext, roots: tuple[Path, ...] | None = None, *,
                        checked: dict[Path, dict[str, Any]] | None = None) -> None:
    """Reject a change of edition when preparing a plan pinned to a VRT inventory."""
    fingerprints = {} if checked is None else checked
    for src in context.config['pipeline']['imagery'].get('sources', []):
        if (expected := src.get('vrt_fingerprints')) is None:
            continue
        folders = src.get('folders')
        if (src.get('type') != 'geotiff_collection' or not isinstance(folders, list) or not folders
                or not all(isinstance(p, str) and p.lower().endswith('.vrt') for p in folders)):
            raise ValueError('La configuració no correspon a l’inventari VRT desat.')
        actual = []
        for folder in folders:
            path = context.resolve_input_path(folder)
            if path not in fingerprints:
                fingerprints[path] = vrt_fingerprint(path, roots)
            actual.append(fingerprints[path])
        if expected != actual:
            raise ValueError('Ha canviat l’ortofoto o alguna peça respecte a l’inventari desat. Cal recuperar la mateixa edició.')


def resolve_reference(token: str, ref: object, roots: Mapping[str, Path]) -> Path:
    """Relocate only via the receiving machine's named roots and verify before use."""
    if not isinstance(ref, dict) or not isinstance(ref.get('root'), str) or not isinstance(ref.get('path'), str):
        raise ValueError('Referència d’ortofoto no vàlida.')
    root = roots.get(ref['root'])
    if root is None:
        raise ValueError(f"Falta l’arrel de dades «{ref['root']}» del paquet vinculat.")
    relative = PurePosixPath(ref['path'])
    if (relative.is_absolute() or '..' in relative.parts or relative.as_posix() != ref['path']
            or '\\' in ref['path'] or ':' in ref['path'] or relative.suffix.lower() != '.vrt'):
        raise ValueError('Ruta de VRT vinculat no vàlida.')
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f'No es troba el VRT vinculat dins de l’arrel «{ref["root"]}».')
    try:
        expected, actual = shared_reference(path, {ref['root']:root})
    except OSError as error:
        raise ValueError(f'Falta una peça del mosaic vinculat «{relative}» o no és llegible.') from error
    if expected != token or actual != ref:
        raise ValueError(f'El VRT o l’inventari de peces ha canviat: {relative}. Cal la mateixa edició de les dades.')
    return path
