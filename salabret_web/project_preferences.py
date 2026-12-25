"""Editable project preferences kept outside the immutable run configuration."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml

from salabret_pipeline.project import ProjectContext, normalize_operators
from salabret_review.crew import CampaignCrew


def save_preference(root: Path, filename: str, data: dict[str, Any]) -> None:
    """Atomically publish a project-owned YAML document."""
    directory = root / "resources"
    if root.resolve() != root or directory.resolve() != directory:
        raise ValueError("Els recursos han de quedar dins del projecte local.")
    path = directory / filename
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"No es pot desar el recurs {filename}.")
    directory.mkdir(exist_ok=True)
    replace_yaml(path, data)


def replace_yaml(path: Path, data: dict[str, Any]) -> None:
    """Atomically replace a validated YAML destination with a private file."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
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


def _people(root: Path) -> dict[str, Any] | None:
    path = root / "resources" / "people.yaml"
    if path.resolve() != path:
        raise ValueError("La llista de persones ha de quedar dins del projecte.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except yaml.YAMLError as error:
        raise ValueError("La llista de persones del projecte no es pot llegir.") from error
    if not isinstance(data, dict) or not isinstance(data.get("team"), list):
        raise ValueError("La llista de persones del projecte no és vàlida.")
    return data


def project_crew(context: ProjectContext | Path) -> CampaignCrew | None:
    """Load named roles only when the operator has configured them."""
    data = _people(context if isinstance(context, Path) else context.root)
    return CampaignCrew.parse(data["crew"]) if data and "crew" in data else None


def save_crew(context: ProjectContext, crew: CampaignCrew) -> None:
    """Persist roles and active display names, excluding all private logins."""
    save_preference(context.root, "people.yaml", {
        "team": [person.name for person in crew.members if person.active],
        "crew": crew.document(),
    })


def project_roster(context: ProjectContext) -> list[str]:
    """Read the current roster, with the original project metadata as a fallback."""
    data = _people(context.root)
    return list(normalize_operators(data["team"] if data else context.config["project"].get("team", [])))
