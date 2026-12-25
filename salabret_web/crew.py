"""Local campaign administration and publication to a configured private pilot."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from salabret_pipeline.project import ProjectContext
from salabret_review.crew import CampaignCrew
from salabret_review.identity import PublishedAccounts, read_access

from .project_preferences import project_crew, project_roster, replace_yaml, save_crew


class CrewAdministration:
    """Keep authorizations on the operator's host and roles in the campaign."""

    def __init__(self, project: ProjectContext, access: Path | None) -> None:
        self.project = project
        self.crew = project_crew(project)
        self.access = access
        self.config: dict[str, Any] = {}
        self.logins: dict[str, str] = {}
        if access:
            config = read_access(access)
            directory = PublishedAccounts.parse(config)
            if config.get("campaign") != project.project_slug:
                raise ValueError("El pilot configurat correspon a una altra campanya.")
            origin = urlsplit(str(config.get("origin", "")))
            if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                    or origin.path or origin.query or origin.fragment):
                raise ValueError("Comprova l’origen HTTPS del pilot.")
            if directory.crew and (not self.crew or directory.crew.campaign_id != self.crew.campaign_id):
                raise ValueError("La campanya i el pilot tenen identificadors diferents.")
            if any(not self.crew or not self.crew.find(rid) for rid in directory.logins.values()):
                raise ValueError("Vincula els identificadors del pilot abans de gestionar-lo des de Persones.")
            self.config = config
            self.logins = {rid: login for login, rid in directory.logins.items()}

    def describe(self) -> dict[str, Any]:
        """Return the editable local roster and an optimistic revision for both files."""
        crew = self.crew
        team = project_roster(self.project)
        members = ([{**member.document(), "login": self.logins.get(member.reviewer_id, "")}
                    for member in crew.members] if crew else
                   [{"name": name, "role": "fisher", "active": True} for name in team])
        return {
            "members": members, "creator_id": crew.creator_id if crew else None,
            "published": self.access is not None,
            "origin": self.config.get("origin"),
            "previous": {"revision": crew.revision if crew else None, "team": team, "logins": self.logins},
        }

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Update roles and publish explicit login grants without opening the pilot GeoPackage."""
        if payload.get("previous") != self.describe()["previous"]:
            raise FileExistsError("La llista o els accessos han canviat. Torna a obrir Persones.")
        rows = payload.get("members")
        crew = self.crew.revise(rows) if self.crew else CampaignCrew.create(rows)
        logins: dict[str, str] = {}
        for person, row in zip(crew.members, rows, strict=True):
            login = row.get("login", "")
            if not isinstance(login, str):
                raise ValueError("Indica el nom de compte de Tailscale.")
            login = login.strip().casefold()
            if not login:
                continue
            if not self.access:
                raise ValueError("Aquesta campanya encara no té un pilot configurat.")
            if login in logins:
                raise ValueError("Cada persona necessita un compte de Tailscale diferent.")
            logins[login] = person.reviewer_id
        publication = {**self.config, "crew": crew.document(), "reviewers": logins}
        PublishedAccounts.parse(publication)
        save_crew(self.project, crew)
        if self.access:
            try:
                replace_yaml(self.access, publication)
            except OSError as error:
                raise ValueError(
                    "Perfils desats localment. El pilot conserva els accessos anteriors; "
                    "comprova el fitxer d’accés i torna a desar."
                ) from error
        self.crew = crew
        self.logins = {rid: login for login, rid in logins.items()}
        return self.describe()
