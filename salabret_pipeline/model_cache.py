"""Install downloaded model weights across filesystem mount boundaries."""

from __future__ import annotations

import errno
import hashlib
import shutil
import tempfile
from pathlib import Path


def verify_weights(path: Path, expected_sha256: str) -> None:
    """Reject unexpected checkpoint bytes before an adapter loads the model."""
    with path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected_sha256:
        raise ValueError(f'Weights checksum mismatch for {path.name}: {actual}')


def cache_downloaded_weights(source: Path, destination: Path) -> None:
    """Move weights into cache, publishing a complete file across devices."""
    if source.resolve() == destination.resolve():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        source.replace(destination)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        with tempfile.NamedTemporaryFile(
            dir=destination.parent,
            prefix=f".{destination.name}-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            staging = Path(stream.name)
        try:
            shutil.copy2(source, staging)
            staging.replace(destination)
            source.unlink()
        finally:
            staging.unlink(missing_ok=True)
