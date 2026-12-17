"""Read-only inspection of checkpoint bytes in one explicit Salabret model cache."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .model_cache import verify_weights


def _file(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root) and path.is_file() and path.stat().st_size > 0


def weight_status(cache: Path, manifest: dict[str, Any], *, verify: bool = False) -> dict[str, Any]:
    """Inspect the declared revision without fetching metadata, importing ML libraries or executing a checkpoint."""
    root = cache.resolve()
    result = {'name': manifest['name'], 'status': 'missing', 'bytes': 0, 'files': 0,
              'revision': manifest['model_revision'], 'sha256_verified': False}
    if manifest['status'] != 'ready':
        return {**result, 'status': 'planned'}
    provider = manifest['download']['provider']
    model = manifest['model_name']
    if provider == 'ultralytics_asset':
        files = [root / 'ultralytics/weights' / Path(model).name]
    else:
        revision = manifest['model_revision']
        if not revision:
            return {**result, 'status': 'unknown_revision'}
        repo = 'models--' + model.replace('/', '--')
        hub = root / 'huggingface'
        if manifest['adapter'] == 'transformers_grounding_dino' and not (hub / repo).is_dir():
            hub = hub / 'hub'
        snapshot = hub / repo / 'snapshots' / revision
        if provider == 'huggingface_hub':
            files = [snapshot / manifest['weights_file']]
        elif provider == 'transformers_pretrained':
            files = [snapshot / 'model.safetensors']
            index = snapshot / 'model.safetensors.index.json'
            if not _file(files[0], root) and _file(index, root):
                try:
                    if index.stat().st_size > 16 * 1024**2:
                        raise ValueError('Oversized weight index')
                    weight_map = json.loads(index.read_bytes())['weight_map']
                    shards = set(weight_map.values())
                    if not shards or not all(isinstance(s, str) and Path(s).name == s and s.endswith('.safetensors') for s in shards):
                        raise ValueError('Invalid shard list')
                except (KeyError, TypeError, AttributeError, ValueError):
                    return {**result, 'status': 'partial'}
                files = [snapshot / name for name in sorted(shards)]
        else:
            return {**result, 'status': 'unknown_provider'}
    found = [f for f in files if _file(f, root)]
    result.update(files=len(found), bytes=sum(f.stat().st_size for f in found))
    if len(found) != len(files):
        return {**result, 'status': 'partial' if found else 'missing'}
    if verify and len(files) == 1 and (expected := manifest.get('weights_sha256')):
        try:
            verify_weights(files[0], expected)
        except ValueError:
            return {**result, 'status': 'checksum_mismatch'}
        result['sha256_verified'] = True
    return {**result, 'status': 'present'}
