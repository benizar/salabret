"""Regression coverage for model downloads crossing Docker bind mounts."""

import errno
from pathlib import Path

import pytest

from salabret_pipeline.model_cache import cache_downloaded_weights


def test_weights_cross_mounts_without_publishing_partial_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EXDEV copies into a sibling before publishing and removing the source."""
    source = tmp_path / "download.pt"
    source.write_bytes(b"complete model weights")
    destination = tmp_path / "cache" / "model.pt"
    replace = Path.replace

    def cross_device_replace(path: Path, target: Path) -> Path:
        if path == source:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        assert not destination.exists()
        assert path.read_bytes() == source.read_bytes()
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", cross_device_replace)
    cache_downloaded_weights(source, destination)

    assert destination.read_bytes() == b"complete model weights"
    assert not source.exists()
    assert list(destination.parent.iterdir()) == [destination]


def test_weights_copy_failure_preserves_source_and_existing_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An interrupted copy leaves no partial cache entry or staging file."""
    source = tmp_path / "download.pt"
    source.write_bytes(b"new weights")
    destination = tmp_path / "cache" / "model.pt"
    destination.parent.mkdir()
    destination.write_bytes(b"previous weights")

    def cross_device_replace(path: Path, target: Path) -> Path:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    def failed_copy(source_path: Path, staging_path: Path) -> None:
        staging_path.write_bytes(b"partial")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "replace", cross_device_replace)
    monkeypatch.setattr("salabret_pipeline.model_cache.shutil.copy2", failed_copy)
    with pytest.raises(OSError, match="No space left"):
        cache_downloaded_weights(source, destination)

    assert source.read_bytes() == b"new weights"
    assert destination.read_bytes() == b"previous weights"
    assert list(destination.parent.iterdir()) == [destination]


def test_weights_already_in_cache_are_unchanged(tmp_path: Path) -> None:
    """A downloader returning the final cache path must not remove it."""
    weights = tmp_path / "model.pt"
    weights.write_bytes(b"weights")
    cache_downloaded_weights(weights, weights)
    assert weights.read_bytes() == b"weights"
