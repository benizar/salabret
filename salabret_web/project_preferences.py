"""Editable project preferences kept outside the immutable run configuration."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml

from salabret_pipeline.project import ProjectContext, normalize_operators


def save_preference(root: Path, filename: str, data: dict[str, Any]) -> None:
    """Atomically publish a project-owned YAML document."""
    directory = root / "resources"
    if root.resolve() != root or directory.resolve() != directory:
        raise ValueError("Els recursos han de quedar dins del projecte local.")
    path = directory / filename
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"No es pot desar el recurs {filename}.")
    directory.mkdir(exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            yaml.safe_dump(data, stream, allow_unicode=True, sort_keys=False)
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def project_roster(context: ProjectContext) -> list[str]:
    """Read the current roster, with the original project metadata as a fallback."""
    path = context.root / "resources" / "people.yaml"
    if path.resolve() != path:
        raise ValueError("La llista de persones ha de quedar dins del projecte.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return list(context.config["project"].get("team", []))
    except yaml.YAMLError as error:
        raise ValueError("La llista de persones del projecte no es pot llegir.") from error
    if not isinstance(data, dict) or not isinstance(data.get("team"), list):
        raise ValueError("La llista de persones del projecte no és vàlida.")
    return list(normalize_operators(data["team"]))
